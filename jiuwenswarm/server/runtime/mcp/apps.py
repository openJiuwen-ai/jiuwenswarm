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

import logging
import time
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, TypeVar

from mcp import types

logger = logging.getLogger(__name__)
T = TypeVar("T")

__all__ = [
    "MCP_APP_MIME_TYPE",
    "list_app_tools",
    "read_app_resource",
    "call_app_tool",
    "call_diagnostic_tool",
    "apply_mcp_apps_patch",
]

MCP_APP_MIME_TYPE = "text/html;profile=mcp-app"
MCP_APP_EXTENSION = "io.modelcontextprotocol/ui"
# Bound on resources/list pages scanned for a ui:// resource's listing metadata.
_MAX_RESOURCE_LIST_PAGES = 10


def _live_client(name: str) -> Any | None:
    """Return the connected openjiuwen MCP client for ``name``, or ``None``."""
    from openjiuwen.core.runner import Runner

    resource_registry = getattr(Runner.resource_mgr, "_resource_registry", None)
    if resource_registry is None:
        return None
    tool_mgr = resource_registry.tool()
    server_ids = list(tool_mgr.get_mcp_server_ids(name))
    if not server_ids:
        # Same fallback as registry.get_mcp_tools: match by server_name.
        for sid, res in getattr(tool_mgr, "_mcp_server_resources", {}).items():
            if getattr(res.config, "server_name", "") == name:
                server_ids.append(sid)
    for sid in server_ids:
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


def _is_model_visible(tool: dict[str, Any]) -> bool:
    """``False`` for app-only tools (``_meta.ui.visibility`` without ``"model"``)."""
    return "model" in _tool_visibility(tool)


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
    if "app" not in _tool_visibility(spec):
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

_raw_call_result: ContextVar[Any] = ContextVar("jws_mcp_raw_call_result", default=None)
# server name -> (fetched_at, {tool name -> ui resourceUri}, {app-only tool
# names}); filled lazily per server, dropped on reconnect and refreshed after
# _UI_RESOURCE_CACHE_TTL_S so tools added/removed/re-linked at runtime are
# picked up.
_UI_RESOURCE_CACHE_TTL_S = 60.0
_ui_resource_cache: dict[str, tuple[float, dict[str, str], frozenset[str]]] = {}
_PATCHED = False


def _resource_uri_of(tool: dict[str, Any]) -> str | None:
    meta = tool.get("_meta") or {}
    ui = meta.get("ui") or {}
    uri = ui.get("resourceUri") or meta.get("ui/resourceUri")
    return uri if isinstance(uri, str) and uri.startswith("ui://") else None


async def _tool_ui_index(client: Any) -> tuple[dict[str, str], frozenset[str]]:
    """``({tool -> ui resourceUri}, {app-only tool names})`` for ``client``."""
    name = str(getattr(client, "_name", "") or "")
    cached = _ui_resource_cache.get(name)
    if cached is not None and time.monotonic() - cached[0] < _UI_RESOURCE_CACHE_TTL_S:
        return cached[1], cached[2]
    if _session_of(client) is None:
        return {}, frozenset()
    result = await _with_session(client, lambda session: session.list_tools())
    uris = {}
    app_only = set()
    for tool in result.tools:
        dumped = _dump(tool)
        uri = _resource_uri_of(dumped)
        if uri:
            uris[tool.name] = uri
        if not _is_model_visible(dumped):
            app_only.add(tool.name)
    hidden = frozenset(app_only)
    _ui_resource_cache[name] = (time.monotonic(), uris, hidden)
    return uris, hidden


async def _ui_resource_uris(client: Any) -> dict[str, str]:
    return (await _tool_ui_index(client))[0]


async def _app_only_tool_names(client: Any) -> frozenset[str]:
    return (await _tool_ui_index(client))[1]


def build_mcp_app_block(
    server: str, tool: str, resource_uri: str, arguments: Any, raw: Any
) -> dict[str, Any]:
    """Return the ``mcp_app`` block attached to an MCP tool's invoke result."""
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

    import importlib

    from openjiuwen.core.foundation.tool.mcp import base as mcp_base

    original_extract = mcp_base.extract_mcp_tool_result_content

    def extract_and_record(tool_result: Any, *args: Any, **kwargs: Any) -> Any:
        _raw_call_result.set(tool_result)
        return original_extract(tool_result, *args, **kwargs)

    # Each client imported the function by name, so patch it where it is used.
    for module_name in ("stdio_client", "sse_client", "streamable_http_client"):
        module = importlib.import_module(
            f"openjiuwen.core.foundation.tool.mcp.client.{module_name}"
        )
        module.extract_mcp_tool_result_content = extract_and_record

    original_invoke = mcp_base.MCPTool.invoke

    async def invoke_with_app(self: Any, inputs: Any, **kwargs: Any) -> Any:
        _raw_call_result.set(None)
        # Defense in depth for tools registered before a server re-marked them
        # app-only: the model must never initiate an app-only tool.
        tool_name = getattr(getattr(self, "card", None), "name", None)
        hidden: frozenset[str] = frozenset()
        try:
            hidden = await _app_only_tool_names(_mcp_client_of(self))
        except Exception:  # noqa: BLE001 - visibility lookup is best effort
            logger.warning("[mcp.apps] visibility lookup failed before invoke", exc_info=True)
        if tool_name in hidden:
            raise PermissionError(f"tool '{tool_name}' is only callable from its MCP App")
        result = await original_invoke(self, inputs, **kwargs)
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
                    _raw_call_result.get(),
                )
        except Exception:  # noqa: BLE001 - never fail a tool call over UI metadata
            logger.warning("[mcp.apps] attaching mcp_app block failed", exc_info=True)
        return result

    mcp_base.MCPTool.invoke = invoke_with_app
    _hide_app_only_tools_from_model()
    _advertise_ui_extension()
    logger.info("[mcp.apps] MCP Apps result patch applied")


def _hide_app_only_tools_from_model() -> None:
    """Drop app-only tools from the tool cards the agent registers.

    MCP Apps: a tool whose ``_meta.ui.visibility`` omits ``"model"`` is
    reserved for its App (e.g. a submit/pay action the user must click) and
    must not be offered to the model. openjiuwen's clients flatten
    ``tools/list`` into ``McpToolCard`` and drop ``_meta``, so filter the cards
    against the raw listing. ``mcp_app.list_tools`` / ``call_app_tool`` use the
    raw session and still see these tools.
    """
    import importlib

    for module_name, class_name in (
        ("stdio_client", "StdioClient"),
        ("sse_client", "SseClient"),
        ("streamable_http_client", "StreamableHttpClient"),
    ):
        module = importlib.import_module(
            f"openjiuwen.core.foundation.tool.mcp.client.{module_name}"
        )
        cls = getattr(module, class_name, None)
        original_list_tools = getattr(cls, "list_tools", None)
        if original_list_tools is None:
            continue

        def make_wrapper(original: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            async def list_tools_for_model(self: Any, *args: Any, **kwargs: Any) -> Any:
                cards = await original(self, *args, **kwargs)
                if not cards:
                    return cards
                # A (re)listing is the moment tools may change: refresh.
                _ui_resource_cache.pop(str(getattr(self, "_name", "") or ""), None)
                try:
                    hidden = await _app_only_tool_names(self)
                except Exception:  # noqa: BLE001 - never break tool listing
                    logger.warning("[mcp.apps] visibility lookup failed for tools/list", exc_info=True)
                    return cards
                if not hidden:
                    return cards
                logger.info(
                    "[mcp.apps] hiding app-only tools from model server=%s tools=%s",
                    getattr(self, "_name", "?"), sorted(hidden),
                )
                return [card for card in cards if getattr(card, "name", None) not in hidden]

            return list_tools_for_model

        cls.list_tools = make_wrapper(original_list_tools)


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

    async def send_request(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        root = getattr(request, "root", None)
        if isinstance(root, types.InitializeRequest):
            capabilities = root.params.capabilities
            extensions = dict(getattr(capabilities, "extensions", None) or {})
            extensions.setdefault(MCP_APP_EXTENSION, {"mimeTypes": [MCP_APP_MIME_TYPE]})
            capabilities.extensions = extensions
        return await original_send_request(self, request, *args, **kwargs)

    ClientSession.send_request = send_request
