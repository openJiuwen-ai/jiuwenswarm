# coding: utf-8
"""MCP Apps (``io.modelcontextprotocol/ui``) host-side helpers.

MCP Apps let a tool declare an interactive UI via ``_meta.ui.resourceUri``
(a ``ui://`` resource with mimeType ``text/html;profile=mcp-app``). The web
frontend renders that HTML in a sandboxed iframe and the app talks back to
the host over postMessage; the host forwards a subset of those requests to
the originating MCP server through the RPCs backed by this module:

  - ``mcp_app.list_tools``    raw ``tools/list`` incl. ``_meta`` (UI links)
  - ``mcp_app.read_resource`` raw ``resources/read`` for a ``ui://`` URI
  - ``mcp_app.call_tool``     raw ``tools/call`` incl. ``structuredContent``

Why raw ``ClientSession`` calls: openjiuwen's MCP clients flatten results
(``list_tools`` keeps only name/description/schema; ``call_tool`` keeps only
extracted content), dropping ``_meta`` and ``structuredContent`` that MCP Apps
depend on. The live connection is shared with the agent via the process-wide
``Runner.resource_mgr`` cache, so no second connection is opened.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, TypeVar

from mcp import types
from openjiuwen.core.foundation.tool import McpServerConfig

logger = logging.getLogger(__name__)
T = TypeVar("T")

__all__ = [
    "MCP_APP_MIME_TYPE",
    "list_app_tools",
    "role_client",
    "list_role_tools",
    "call_role_tool",
    "read_app_resource",
    "call_app_tool",
    "call_diagnostic_tool",
    "apply_mcp_apps_patch",
]

MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"
MCP_APP_EXTENSION = "io.modelcontextprotocol/ui"
# Bound on resources/list pages scanned for a ui:// resource's listing metadata.
_MAX_RESOURCE_LIST_PAGES = 10


async def _check_app_endpoint(client: Any) -> None:
    """Recheck sharing and instance identity even for pooled MCP clients."""
    name = getattr(client, "_name", "")
    server_id = getattr(client, "_server_id", "")
    if not isinstance(name, str) or not name.startswith("jwapp_") or not str(server_id).startswith(name + "-"):
        return
    from jiuwenswarm.extensions.app_market.app_mcp import chat_entry

    current = await asyncio.to_thread(chat_entry, name)
    if not current or current["url"] != client.server_path or not server_id.startswith(current["server_id"]):
        raise PermissionError("Application MCP is unavailable")


def _tool_manager() -> Any | None:
    """Use the same tool registry for both name and exact server ID lookups."""
    from openjiuwen.core.runner import Runner

    registry = getattr(Runner.resource_mgr, "_resource_registry", None)
    return registry.tool() if registry is not None else None


def _live_client(name: str) -> Any | None:
    """Return the connected openjiuwen MCP client for name, or None."""
    tool_mgr = _tool_manager()
    if tool_mgr is None:
        return None
    server_ids = list(tool_mgr.get_mcp_server_ids(name))
    if not server_ids:
        # Same fallback as registry.get_mcp_tools: match by server_name.
        for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
            if getattr(res.config, "server_name", "") == name:
                server_ids.append(sid)
    from jiuwenswarm.common.mcp_config import mcp_owner_prefix

    owner = mcp_owner_prefix()
    for sid in server_ids:
        if owner and not str(sid).startswith(owner):
            continue
        client = tool_mgr.get_mcp_client(sid)
        if client is not None and _session_of(client) is not None:
            return client
    return None


async def _client_for(name: str) -> Any:
    """Return the connected MCP client for server ``name``, connecting if needed.

    Raises ``KeyError`` when the server is unknown or cannot be connected.
    """
    n = str(name or "").strip()
    if not n:
        raise ValueError("mcp server name is required")
    client = _live_client(n)
    if client is None:
        from jiuwenswarm.common.mcp_config import probe_mcp_live_connection

        ok, reason = await probe_mcp_live_connection(n)
        client = _live_client(n) if ok else None
        if client is None:
            raise KeyError(f"mcp '{n}' is not connected: {reason or 'no live session'}")
    await _check_app_endpoint(client)
    return client


def _session_of(client: Any) -> Any:
    """The live ``ClientSession`` of an openjiuwen MCP client, or ``None``.

    openjiuwen exposes no public accessor for it, and MCP Apps needs the raw
    session to keep ``_meta`` and ``structuredContent`` (see module docstring).
    """
    return getattr(client, "_session", None)


def _mcp_client_of(tool: Any) -> Any:
    """The MCP client behind an openjiuwen ``MCPTool`` (no public accessor)."""
    return getattr(tool, "_mcp_client", None)


async def _with_session(client: Any, operation: Callable[[Any], Awaitable[T]]) -> T:
    """Run ``operation(session)``, reconnecting once on a transport error.

    These calls use the raw ``ClientSession`` (to keep ``_meta`` and
    ``structuredContent``) and so bypass openjiuwen's ``@with_reconnect``.
    A dead stdio subprocess or dropped HTTP session would otherwise fail
    every call until restart; reuse openjiuwen's reconnect instead.
    """
    from openjiuwen.core.foundation.tool.mcp.client.reconnect import (
        is_retryable_transport_error,
        reconnect,
    )

    try:
        return await operation(_session_of(client))
    except Exception as exc:  # noqa: BLE001 - classified below
        if not is_retryable_transport_error(exc):
            raise
        logger.warning("[mcp.apps] transport error on %s, reconnecting: %r", getattr(client, "_name", "?"), exc)
        if not await reconnect(client):
            raise
        # The server may come back with a different tool list.
        _ui_resource_cache.pop(str(getattr(client, "_name", "") or ""), None)
        return await operation(_session_of(client))


def _dump(model: Any) -> Any:
    """Serialize an MCP SDK pydantic model preserving wire names (``_meta``)."""
    if hasattr(model, "model_dump"):
        return model.model_dump(mode="json", by_alias=True, exclude_none=True)
    return model


def _tool_visibility(tool: dict[str, Any]) -> list[str]:
    ui = (tool.get("_meta") or {}).get("ui") or {}
    visibility = ui.get("visibility")
    return list(visibility) if isinstance(visibility, list) else ["model", "app"]


def is_app_tool(tool: dict[str, Any]) -> bool:
    """Check MCP Apps visibility before exposing a tool to an app."""
    return "app" in _tool_visibility(tool)


def is_role_tool(tool: dict[str, Any]) -> bool:
    """An application role may expose only tools visible to both app and model."""
    visibility = _tool_visibility(tool)
    return "model" in visibility and "app" in visibility


async def role_client(config: McpServerConfig) -> Any:
    """Resolve the exact configured instance, even when multiple clients share a name."""
    from openjiuwen.core.runner import Runner

    manager = Runner.resource_mgr
    server_id = config.server_id
    if manager.get_mcp_server_config(server_id) is None:
        if config.params.get("host_oauth_binding"):
            from jiuwenswarm.common.mcp_dynamic_token_patch import apply_mcp_dynamic_token_patch
            apply_mcp_dynamic_token_patch()
        await manager.add_mcp_server(config, tag="agent.mcp", timeout=30)
    if manager.get_mcp_server_config(server_id) != config:
        raise PermissionError("MCP connection configuration changed")
    tool_mgr = _tool_manager()
    client = tool_mgr.get_mcp_client(server_id) if tool_mgr is not None else None
    if client is None or _session_of(client) is None:
        raise ValueError("MCP service unavailable")
    return client


async def list_role_tools(client: Any) -> list[dict[str, Any]]:
    """Discover tools on the selected connection. Only discovery may be retried."""
    result = await _with_session(client, lambda session: session.list_tools())
    return [item for item in map(_dump, result.tools) if is_role_tool(item)]


async def call_role_tool(client: Any, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Recheck visibility and dispatch once. A lost reply can follow a successful write."""
    if not any(item["name"] == name for item in await list_role_tools(client)):
        raise PermissionError("MCP tool is no longer visible to the role")
    result = _dump(await _session_of(client).call_tool(name, arguments=arguments))
    return {key: result[key] for key in ("content", "structuredContent", "isError") if key in result}


async def list_app_tools(name: str) -> list[dict[str, Any]]:
    """Return the server's raw tool list (name, schema, annotations, ``_meta``)."""
    client = await _client_for(name)
    result = await _with_session(client, lambda session: session.list_tools())
    return [_dump(tool) for tool in result.tools]


async def _listed_ui_meta(client: Any, uri: str) -> dict[str, Any]:
    """``_meta.ui`` declared for ``uri`` on ``resources/list`` (``{}`` if none)."""
    cursor = None
    for _ in range(_MAX_RESOURCE_LIST_PAGES):
        params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
        page = await _with_session(client, lambda session: session.list_resources(params=params))
        for resource in page.resources:
            if str(resource.uri) == uri:
                ui = (_dump(resource).get("_meta") or {}).get("ui")
                return dict(ui) if isinstance(ui, dict) else {}
        cursor = page.nextCursor
        if not cursor:
            break
    return {}


async def read_app_resource(name: str, uri: str) -> dict[str, Any]:
    """Read a ``ui://`` resource; returns the raw ``ReadResourceResult``.

    MCP Apps allows ``_meta.ui`` (csp, permissions, prefersBorder, ...) on the
    ``resources/list`` entry and/or the ``resources/read`` content; content
    metadata wins. Listing metadata is merged in underneath as the fallback.
    """
    u = str(uri or "").strip()
    if not u.startswith("ui://"):
        raise ValueError("only ui:// resources can be read by MCP Apps")
    client = await _client_for(name)
    result = _dump(await _with_session(client, lambda session: session.read_resource(u)))
    try:
        listed_ui = await _listed_ui_meta(client, u)
    except Exception:  # noqa: BLE001 - resources/list is optional for servers
        logger.debug("[mcp.apps] resources/list unavailable for %s", name, exc_info=True)
        listed_ui = {}
    if listed_ui:
        for content in result.get("contents") or []:
            if content.get("uri") not in (None, u):
                continue
            meta = dict(content.get("_meta") or {})
            content_ui = meta.get("ui") if isinstance(meta.get("ui"), dict) else {}
            meta["ui"] = {**listed_ui, **content_ui}
            content["_meta"] = meta
    return result


async def call_app_tool(name: str, tool: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Call ``tool`` on server ``name`` on behalf of an MCP App.

    Tools whose ``_meta.ui.visibility`` excludes ``"app"`` are model-only and
    must not be callable from an app. Returns the raw ``CallToolResult``.
    """
    t = str(tool or "").strip()
    if not t:
        raise ValueError("tool name is required")
    if arguments is not None and not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    tools = {item.get("name"): item for item in await list_app_tools(name)}
    spec = tools.get(t)
    if spec is None:
        raise KeyError(f"tool '{t}' not found on mcp '{name}'")
    if not is_app_tool(spec):
        raise PermissionError(f"tool '{t}' is not visible to apps")
    client = await _client_for(name)
    logger.info("[mcp.apps] app-initiated tools/call server=%s tool=%s", name, t)
    return _dump(await _with_session(client, lambda session: session.call_tool(t, arguments=arguments or {})))


async def call_diagnostic_tool(
    name: str,
    tool: str,
    arguments: dict[str, Any] | None,
) -> dict[str, Any]:
    """Call a model-facing MCP tool for trusted setup diagnostics.

    Unlike :func:`call_app_tool`, this path allows tools without MCP Apps
    visibility. It is used by AgentServer-side readiness checks and must not
    be exposed as an MCP App operation.
    """

    t = str(tool or "").strip()
    if not t:
        raise ValueError("tool name is required")
    if arguments is not None and not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    client = await _client_for(name)
    logger.info("[mcp.apps] diagnostic tools/call server=%s tool=%s", name, t)
    return _dump(
        await _with_session(
            client,
            lambda session: session.call_tool(t, arguments=arguments or {}),
        )
    )


# --- Agent tool-call path: surface the UI link + raw result to the chat -----
#
# The agent calls MCP tools through openjiuwen's ``MCPTool.invoke``, whose
# result reaches the web UI as ``chat.tool_result.raw_output``. We add an
# ``mcp_app`` block to that dict for tools that declare a UI, so the frontend
# can mount the app with the tool input/result. ``render_for_llm`` reads only
# ``output["result"]``, so the model-facing text is unchanged.

# Raw CallToolResult for the invoke in flight. A mutable list is stored so a
# child task created by the client (asyncio.wait_for runs the SDK call in a
# new task) inherits the same object and its append stays visible to the
# invoking task.
_raw_result_sink: ContextVar[list[Any] | None] = ContextVar(
    "jws_mcp_raw_result_sink", default=None
)
# server name -> (fetched_at, {tool name -> ui resourceUri}); filled lazily per
# server, dropped on reconnect and refreshed after _UI_RESOURCE_CACHE_TTL_S so
# tools added/removed/re-linked at runtime are picked up.
_UI_RESOURCE_CACHE_TTL_S = 60.0
_ui_resource_cache: dict[str, tuple[float, dict[str, str]]] = {}
_PATCHED = False


def _remember_raw_result(tool_result: Any) -> None:
    """Record a raw ``CallToolResult`` for the invoke that is in flight."""
    sink = _raw_result_sink.get()
    if sink is not None:
        sink.append(tool_result)


def _resource_uri_of(tool: dict[str, Any]) -> str | None:
    meta = tool.get("_meta") or {}
    ui = meta.get("ui") or {}
    uri = ui.get("resourceUri") or meta.get("ui/resourceUri")
    return uri if isinstance(uri, str) and uri.startswith("ui://") else None


async def _ui_resource_uris(client: Any) -> dict[str, str]:
    name = str(getattr(client, "_name", "") or "")
    cached = _ui_resource_cache.get(name)
    if cached is not None and time.monotonic() - cached[0] < _UI_RESOURCE_CACHE_TTL_S:
        return cached[1]
    if _session_of(client) is None:
        return {}
    result = await _with_session(client, lambda session: session.list_tools())
    uris = {}
    for tool in result.tools:
        uri = _resource_uri_of(_dump(tool))
        if uri:
            uris[tool.name] = uri
    _ui_resource_cache[name] = (time.monotonic(), uris)
    return uris


def _result_text(result: Any) -> str | None:
    """Best-effort text of an ``MCPTool.invoke`` result for the fallback."""
    value = result
    if isinstance(value, dict):
        value = value.get("result", value)
    data = getattr(value, "data", None)  # openjiuwen McpToolResult
    if data is not None:
        value = data.get("result", data) if isinstance(data, dict) else data
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def build_mcp_app_block(
    server: str,
    tool: str,
    resource_uri: str,
    arguments: Any,
    raw: Any,
    *,
    result: Any = None,
) -> dict[str, Any]:
    """Return the ``mcp_app`` block attached to an MCP tool's invoke result.

    ``raw`` is the captured ``CallToolResult``. When capture failed, a
    text-only result is synthesized from the invoke result so the app still
    receives ``ui/notifications/tool-result`` instead of loading forever.
    """
    block: dict[str, Any] = {
        "server": server,
        "tool": tool,
        "resourceUri": resource_uri,
        "arguments": arguments if isinstance(arguments, dict) else {},
    }
    if raw is not None:
        # Full CallToolResult as the app expects it (ui/notifications/tool-result).
        block["toolResult"] = _dump(raw)
        return block
    text = _result_text(result)
    logger.warning(
        "[mcp.apps] raw tool result not captured for %s/%s; synthesizing toolResult",
        server,
        tool,
    )
    content = [{"type": "text", "text": text}] if text is not None else []
    block["toolResult"] = {"content": content}
    return block


def apply_mcp_apps_patch() -> None:
    """Capture raw MCP results and tag UI-linked tool results. Idempotent.

    Must run before any ``MCPTool`` is constructed: openjiuwen's ``_ToolMeta``
    copies ``invoke`` onto each instance at construction, so tools created
    earlier keep the unpatched method. The agent server applies it in its
    constructor, before any request can register an MCP server.
    """
    global _PATCHED
    if _PATCHED:
        return
    _PATCHED = True

    from openjiuwen.core.foundation.tool.mcp import base as mcp_base
    from mcp.client.session import ClientSession

    # Capture at the SDK boundary: every transport client — including the
    # browser_move subclass that skips openjiuwen's extraction hook — calls
    # ClientSession.call_tool for the raw CallToolResult.
    original_call_tool = ClientSession.call_tool

    if not getattr(original_call_tool, "_jws_mcp_apps_capture", False):

        async def call_tool_capture(self: Any, *args: Any, **kwargs: Any) -> Any:
            tool_result = await original_call_tool(self, *args, **kwargs)
            _remember_raw_result(tool_result)
            return tool_result

        setattr(call_tool_capture, "_jws_mcp_apps_capture", True)
        ClientSession.call_tool = call_tool_capture

    original_invoke = mcp_base.MCPTool.invoke

    if not getattr(original_invoke, "_jws_mcp_apps_invoke", False):

        async def invoke_with_app(self: Any, inputs: Any, **kwargs: Any) -> Any:
            await _check_app_endpoint(_mcp_client_of(self))
            sink: list[Any] = []
            token = _raw_result_sink.set(sink)
            try:
                result = await original_invoke(self, inputs, **kwargs)
            finally:
                _raw_result_sink.reset(token)
            if not isinstance(result, dict):
                return result
            try:
                client = _mcp_client_of(self)
                tool = self.card.name
                resource_uri = (await _ui_resource_uris(client)).get(tool)
                if resource_uri:
                    result["mcp_app"] = build_mcp_app_block(
                        str(getattr(client, "_name", "")),
                        tool,
                        resource_uri,
                        inputs,
                        sink[-1] if sink else None,
                        result=result,
                    )
            except Exception:  # noqa: BLE001 - never fail a tool call over UI metadata
                logger.warning("[mcp.apps] attaching mcp_app block failed", exc_info=True)
            return result

        setattr(invoke_with_app, "_jws_mcp_apps_invoke", True)
        mcp_base.MCPTool.invoke = invoke_with_app

    _advertise_ui_extension()
    logger.info("[mcp.apps] MCP Apps result patch applied")


def _advertise_ui_extension() -> None:
    """Declare MCP Apps support in every MCP ``initialize`` handshake.

    Servers SHOULD only expose UI-linked tools/resources to clients that
    advertise ``capabilities.extensions["io.modelcontextprotocol/ui"]`` with a
    supported MIME type. openjiuwen builds its ``ClientSession`` without it and
    the SDK constructs capabilities inline, so add it to the outgoing
    ``InitializeRequest`` (``ClientCapabilities`` allows extra fields).
    """
    from mcp.client.session import ClientSession

    original_send_request = ClientSession.send_request
    if getattr(original_send_request, "_jws_mcp_apps_extension", False):
        return

    async def send_request(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        root = getattr(request, "root", None)
        if isinstance(root, types.InitializeRequest):
            capabilities = root.params.capabilities
            extensions = dict(getattr(capabilities, "extensions", None) or {})
            extensions.setdefault(MCP_APP_EXTENSION, {"mimeTypes": [MCP_APP_MIME_TYPE]})
            capabilities.extensions = extensions
        return await original_send_request(self, request, *args, **kwargs)

    setattr(send_request, "_jws_mcp_apps_extension", True)
    ClientSession.send_request = send_request
