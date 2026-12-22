# coding: utf-8
"""Inject a per-call timeout into openjiuwen's MCP HTTP clients.

Why this exists: ``MCPTool.invoke`` calls ``call_tool`` without a ``timeout``,
and the stock ``StreamableHttpClient.call_tool`` / ``list_tools`` await
``self._session.call_tool(...)`` / ``self._session.list_tools()`` with no
``asyncio.wait_for`` around them. When a remote streamable-http MCP server
process is killed mid-session, the underlying SSE read is governed by the MCP
SDK's ``sse_read_timeout`` (default 300s), so the call hangs for minutes —
neither failing nor timing out, which surfaces as an forever-spinning TUI
spinner and the agent repeatedly retrying the tool.

This patch is applied once at process startup (from
``JiuWenSwarmDeepAdapter.__init__``):

  A. Wrap ``call_tool`` / ``list_tools`` on the HTTP transports with
     ``anyio.fail_after``. On timeout, clients with lazy reconnect detach the
     dead session and recover on the next call; older clients are disconnected
     so the next call fails fast with "Not connected".

     NB: must use ``anyio.fail_after`` (a cancel scope), *not*
     ``asyncio.wait_for``. The MCP SDK runs its streamable-http transport
     inside an anyio task group; ``asyncio.wait_for`` runs the wrapped
     coroutine in a *different* asyncio Task, which collides with anyio's
     cancel-scope/Task invariants and corrupts the session — healthy calls
     then start failing with "Not connected". ``anyio.fail_after`` cancels
     within the current task, so it stays compatible with the SDK's scopes.
  B. Monkeypatch ``ToolMgr._create_client`` so ``config.params["timeout_s"]``
     (i.e. ``/mcp add ... --timeout_s N``) is stamped onto the client instance
     as ``_jws_call_timeout`` and honored by (A) and by connect. Falls back to
     ``DEFAULT_CALL_TIMEOUT`` when unset.

Both transforms are idempotent: a module-level ``_PATCHED`` guard makes the
whole function a no-op on repeat calls.

The connector value is also copied onto the ability-manager tool card as
``properties["resilience"]["timeout_s"]`` after ``list_tool_info``. That path
builds MCP cards without properties, and ``AbilityManager`` otherwise uses a
300s call budget, so a configured connector timeout never reached the call.
"""
from __future__ import annotations

from typing import Any
import anyio

from openjiuwen.core.common.logging import logger

_PATCHED = False
# (cls, name) pairs already wrapped — idempotency guard independent of
# _PATCHED, so we don't stamp attributes onto function objects (which would
# need a mypy ``[attr-defined]`` type-ignore).
_wrapped_methods: set[tuple[type, str]] = set()
#: Fallback per-call timeout (seconds) when ``--timeout_s`` is not supplied.
DEFAULT_CALL_TIMEOUT = 30.0

__all__ = [
    "apply_mcp_call_timeout_patch",
    "DEFAULT_CALL_TIMEOUT",
    "stamp_mcp_tool_card_timeouts",
]


def _positive_timeout_s(server: Any) -> float | None:
    """Return a connector's configured call timeout, or None when unset."""
    params = getattr(server, "params", None)
    if not isinstance(params, dict):
        return None
    raw = params.get("timeout_s")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0:
        return None
    return float(raw)


def stamp_mcp_tool_card_timeouts(manager: Any) -> None:
    """Copy each MCP server's ``timeout_s`` onto its ability-manager tool cards.

    No-op for servers that did not configure a positive timeout, so standalone
    connectors keep the 300s call budget. An already-equal value is left as-is.
    A card that rejects the write is skipped and logged so discovery still
    returns the tool list.
    """
    servers = getattr(manager, "_mcp_servers", None) or {}
    tools = getattr(manager, "_tools", None)
    if not isinstance(servers, dict) or not isinstance(tools, dict):
        return
    for server_key, server in servers.items():
        timeout_s = _positive_timeout_s(server)
        if timeout_s is None:
            continue
        server_id = str(getattr(server, "server_id", "") or "")
        if not server_id:
            continue
        names = {
            str(server_key or ""),
            str(getattr(server, "server_name", "") or ""),
        }
        prefixes = tuple(f"{server_id}.{name}." for name in names if name)
        if not prefixes:
            continue
        for card in list(tools.values()):
            card_id = "?"
            try:
                card_id = str(getattr(card, "id", "") or "")
                if not card_id.startswith(prefixes):
                    continue
                properties = getattr(card, "properties", None)
                if not isinstance(properties, dict):
                    properties = {}
                resilience = properties.get("resilience")
                if not isinstance(resilience, dict):
                    resilience = {}
                if resilience.get("timeout_s") == timeout_s:
                    continue
                card.properties = {
                    **properties,
                    "resilience": {**resilience, "timeout_s": timeout_s},
                }
            except Exception as exc:  # noqa: BLE001 — best-effort, must not break discovery
                logger.warning(
                    "[mcp-timeout] failed to stamp timeout_s=%.1fs onto tool card %r: %r",
                    timeout_s,
                    card_id,
                    exc,
                )


def _wrap_ability_manager_card_timeout() -> None:
    """Stamp connector timeouts onto the cards AbilityManager actually reads."""
    from openjiuwen.core.single_agent.ability_manager import AbilityManager

    key = (AbilityManager, "list_tool_info")
    if key in _wrapped_methods or not hasattr(AbilityManager, "list_tool_info"):
        return
    _wrapped_methods.add(key)
    orig_list = getattr(AbilityManager, "list_tool_info")

    async def list_tool_info(self, *args, **kwargs):
        result = await orig_list(self, *args, **kwargs)
        stamp_mcp_tool_card_timeouts(self)
        return result

    setattr(AbilityManager, "list_tool_info", list_tool_info)


def apply_mcp_call_timeout_patch(default_timeout: float = DEFAULT_CALL_TIMEOUT) -> None:
    """Apply the per-call MCP timeout patch. Idempotent per process."""
    global _PATCHED
    if _PATCHED:
        return
    _PATCHED = True

    from openjiuwen.core.foundation.tool.mcp.client.streamable_http_client import (
        StreamableHttpClient,
    )
    from openjiuwen.core.foundation.tool.mcp.client.sse_client import SseClient
    from openjiuwen.core.runner.resources_manager.tool_manager import ToolMgr

    def _resolve_timeout(client: Any, explicit: Any) -> float:
        # Explicit kwarg wins (currently never passed by invoke, but keeps the
        # signature honest); then the per-instance value stamped by (B); then
        # the module default.
        if isinstance(explicit, (int, float)) and explicit > 0:
            return float(explicit)
        stamped = getattr(client, "_jws_call_timeout", None)
        if isinstance(stamped, (int, float)) and stamped > 0:
            return float(stamped)
        return default_timeout

    def _wrap_with_timeout(cls: type, name: str) -> None:
        if (cls, name) in _wrapped_methods:
            return
        _wrapped_methods.add((cls, name))
        orig = getattr(cls, name)

        async def wrapped(self, *args, **kwargs):
            timeout = _resolve_timeout(self, kwargs.get("timeout"))
            # SSE re-defaults a missing timeout to 60s; forward ours.
            call_kwargs = {**kwargs, "timeout": timeout}
            try:
                # anyio.fail_after (cancel scope) — NOT asyncio.wait_for: the
                # latter runs the coroutine in a separate asyncio Task, which
                # breaks anyio's cancel-scope invariants inside the MCP SDK
                # transport and corrupts the session on healthy calls.
                with anyio.fail_after(timeout):
                    return await orig(self, *args, **call_kwargs)
            except TimeoutError:
                logger.warning(
                    "[mcp-timeout] %s.%s timed out after %.1fs, releasing client: %s",
                    cls.__name__,
                    name,
                    timeout,
                    getattr(self, "_server_path", "?"),
                )
                if hasattr(self, "_lazy_reconnect"):
                    # Detach the dead session; the next call lazily reconnects
                    # on the owner task. Awaiting disconnect here would block
                    # behind that queue.
                    setattr(self, "_lazy_reconnect", True)
                    setattr(self, "_session", None)
                else:
                    # Older clients: tear down so the next call fails fast.
                    try:
                        await self.disconnect()
                    except BaseException as disc_exc:  # noqa: BLE001
                        from jiuwenswarm.server.runtime.mcp.exc_group import (
                            reraise_as_exception,
                        )
                        try:
                            reraise_as_exception(disc_exc)
                        except Exception as coerce_exc:  # noqa: BLE001
                            logger.warning(
                                "[mcp-timeout] %s.%s disconnect after timeout also failed: %r",
                                cls.__name__,
                                name,
                                coerce_exc,
                            )
                raise
            except BaseException as exc:
                # The mcp SDK's streamablehttp_client runs inside an anyio task
                # group. When the server returns an HTTP error (403/500/...),
                # the task-group teardown raises a BaseExceptionGroup containing
                # the real exception (e.g. httpx.HTTPStatusError) PLUS a
                # GeneratorExit (from the generator-based client context being
                # closed). A BaseExceptionGroup containing GeneratorExit is NOT
                # an Exception subclass, so every `except Exception` above and
                # in the handler escapes it → the frontend hangs forever.
                # Coerce it back into a catchable Exception (re-raises the
                # HTTPStatusError on its own when possible, wraps the rest).
                from jiuwenswarm.server.runtime.mcp.exc_group import (
                    reraise_as_exception,
                )
                reraise_as_exception(exc)

        setattr(cls, name, wrapped)

    def _wrap_connect_with_config_timeout(cls: type) -> None:
        """Pass timeout_s into connect without an outer cancel scope."""
        key = (cls, "connect")
        if key in _wrapped_methods:
            return
        _wrapped_methods.add(key)
        orig = getattr(cls, "connect")

        async def wrapped(self, *args, **kwargs):
            explicit = kwargs.get("timeout")
            if not isinstance(explicit, (int, float)) or explicit <= 0:
                stamped = getattr(self, "_jws_call_timeout", None)
                if isinstance(stamped, (int, float)) and stamped > 0:
                    kwargs["timeout"] = float(stamped)
            return await orig(self, *args, **kwargs)

        setattr(cls, "connect", wrapped)

    # (A) HTTP long-poll transports — same failure mode when the server dies.
    # call_tool / list_tools are the hot path. They enter and exit the MCP SDK's
    # anyio task-group scope within the same call, so anyio.fail_after's cancel
    # scope stays correctly paired.
    #
    # connect is not wrapped in fail_after: it leaves the SDK task-group scope
    # open until disconnect(), so an outer cancel scope would break later calls.
    for cls in (StreamableHttpClient, SseClient):
        _wrap_with_timeout(cls, "call_tool")
        _wrap_with_timeout(cls, "list_tools")
        _wrap_connect_with_config_timeout(cls)

    # (B) Thread config.params["timeout_s"] (--timeout_s) onto each client so
    # (A) can pick it up. NOTE: if the browser-move client patch is applied
    # *after* this one it rebinds ToolMgr._create_client and would shadow this
    # stamp for streamable-http; the common case (no browser tool) is unaffected.
    _orig_create_client = getattr(ToolMgr, "_create_client")

    def _create_client_with_timeout(config):
        client = _orig_create_client(config)
        timeout_s = (getattr(config, "params", None) or {}).get("timeout_s")
        if isinstance(timeout_s, (int, float)) and timeout_s > 0:
            try:
                # setattr (not attribute assignment): McpClient has no
                # _jws_call_timeout field, so direct assignment is an mypy
                # [attr-defined] error. setattr keeps it dynamic & lint-clean.
                setattr(client, "_jws_call_timeout", float(timeout_s))
            except Exception as exc:
                # Don't silently drop the user's --timeout_s. If this client
                # can't hold the attribute (e.g. __slots__ without the field,
                # or a proxy object), surface it so ops notices the silent
                # fallback to DEFAULT_CALL_TIMEOUT instead of debugging blind.
                logger.warning(
                    "[mcp-timeout] failed to apply timeout_s=%.1fs to MCP client "
                    "%s: %r — falling back to default timeout",
                    float(timeout_s),
                    getattr(config, "server_name", "?"),
                    exc,
                )
        return client

    # setattr (not direct assignment): rebinding a staticmethod on the class is
    # an mypy [assignment] error; setattr keeps the monkeypatch lint-clean
    # (no type: ignore needed).
    setattr(ToolMgr, "_create_client", staticmethod(_create_client_with_timeout))
    _wrap_ability_manager_card_timeout()

    logger.info(
        "[mcp-timeout] patch applied (default_timeout=%.1fs, covered=StreamableHttpClient,SseClient)",
        default_timeout,
    )
