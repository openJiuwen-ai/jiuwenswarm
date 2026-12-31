# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Session-local discovery for optional Web MCPs using Core's progressive tools."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

from openjiuwen.core.foundation.tool.mcp.base import mcp_model_tool_name
from openjiuwen.core.foundation.tool.schema import McpToolInfo
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.progressive_tool_rail import ProgressiveToolRail, _DeferredToolDocument
from openjiuwen.harness.tools.base_tool import ToolOutput

from jiuwenswarm.common import mcp_discovery_cache as cache
from jiuwenswarm.common.config import get_mcp_server_config
from jiuwenswarm.common.i18n import resolved_runtime_language

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingServer:
    recipe: str
    description: str
    tools: tuple[McpToolInfo, ...]


def _snapshot(adapter: Any, name: str) -> PendingServer | None:
    # "enabled" in marketplace state controls defaults. The caller has
    # already resolved the per-session selection, including manual servers.
    entry = get_mcp_server_config(name)
    if not entry or entry.get("dynamic_token_url"):
        return None
    cfg = adapter._build_mcp_server_config(entry)
    if cfg is None or (cfg.params or {}).get("host_oauth_binding"):
        return None
    recipe = cache.signature(cfg)
    tools = tuple(
        McpToolInfo(
            name=mcp_model_tool_name(name, row["name"]), server_name=name,
            description=row["description"], parameters=row["parameters"],
        )
        for row in cache.read(name, recipe)
        if cfg.allowed_tools is None or row["name"] in cfg.allowed_tools
    )
    return PendingServer(recipe, str(entry.get("description") or "")[:240], tools)


class DeferredMcpRail(ProgressiveToolRail):
    """Index cached schemas without installing fake or executable ToolCards."""

    def __init__(self, config: Any, adapter: Any) -> None:
        super().__init__(config)
        self._adapter = adapter
        self.pending: dict[str, PendingServer] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def defer(self, name: str) -> bool:
        """Replace the pending view on each turn, including after a settings edit."""
        if not cache.enabled(name) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", name):
            self.pending.pop(name, None)
            return False
        if self._live(name) is not None:
            self.pending.pop(name, None)
            return False
        try:
            snapshot = await asyncio.to_thread(_snapshot, self._adapter, name)
        except (TypeError, ValueError, OSError):
            logger.warning("MCP metadata unavailable for %s, using regular registration", name)
            snapshot = None
        if snapshot is None:
            self.pending.pop(name, None)
            return False
        if self.pending.get(name) != snapshot:
            self.pending[name] = snapshot
        return True

    def _live(self, name: str) -> Any:
        return next((cfg for cfg in self._adapter._registered_mcp_servers.values()
                     if cfg.server_name == name), None)

    def _list_registered_deferred_tool_documents(self, agent: Any = None) -> list:
        documents = super()._list_registered_deferred_tool_documents(agent)
        known = {doc.tool_info.name for doc in documents}
        for server in self.pending.values():
            for tool in server.tools:
                if tool.name not in known:
                    documents.append(_DeferredToolDocument(
                        tool_info=tool, display_description=tool.description,
                    ))
                    known.add(tool.name)
        return documents

    async def before_model_call(self, ctx: Any) -> None:
        builder = self._get_prompt_builder(ctx)
        section = "pending_mcp_servers"
        builder.remove_section(section)
        missing = [
            f"- mcp_{name} {server.description}".strip()
            for name, server in sorted(self.pending.items()) if not server.tools
        ]
        if missing:
            entries = "\n".join(missing)
            builder.add_section(PromptSection(
                name=section,
                priority=75,
                content={
                    "cn": "以下 MCP 尚未列出工具。仅在需要时，用 tool_search 查询对应的完整 mcp_ 名称。\n" + entries,
                    "en": "MCP tools not listed yet. Only if needed, use tool_search with the exact mcp_ name.\n"
                          + entries,
                },
            ))
        await super().before_model_call(ctx)

    async def _connect(self, name: str) -> bool:
        """Join the existing prewarm/ResourceKernel path only on demand."""
        async with self._locks.setdefault(name, asyncio.Lock()):
            snapshot = self.pending.get(name)
            if snapshot is None:
                return name in self._adapter._session_selected_mcp and self._live(name) is not None
            adapter = self._adapter
            if not cache.enabled(name) or name not in adapter._session_selected_mcp:
                return False
            registered = None
            try:
                current = await asyncio.to_thread(_snapshot, adapter, name)
                if current is None or current.recipe != snapshot.recipe:
                    return False
                if self.pending.get(name) is not snapshot:
                    return False
                await asyncio.wait_for(adapter.register_mcp_by_name(name), timeout=30)
                cfg = self._live(name)
                if cfg is None:
                    return False
                registered = cfg
                if (name not in adapter._session_selected_mcp or self.pending.get(name) is not snapshot
                        or cache.signature(cfg) != snapshot.recipe):
                    return False
                # Core materializes live cards lazily; do this before delegating
                # search or dispatch, keeping its normal permissions and checks.
                await adapter._instance.ability_manager.list_tool_info()
                if name not in adapter._session_selected_mcp or self.pending.get(name) is not snapshot:
                    return False
                registered = None
                self.pending.pop(name, None)
                from openjiuwen.core.runner import Runner

                await cache.remember(cfg, Runner.resource_mgr)
                return name in adapter._session_selected_mcp and self._live(name) is cfg
            except Exception:
                logger.warning("Deferred MCP discovery failed for %s", name)
                return False
            finally:
                # Roll back only the exact registration owned by this attempt.
                # A concurrent reconnect may already have replaced it.
                if registered is not None and self._live(name) is registered:
                    await adapter.unregister_mcp_by_name(name)

    async def _search_tools(self, query: str, limit: int = 5, session: Any = None) -> list[dict]:
        for name, server in tuple(self.pending.items()):
            if not server.tools and query.strip() == f"mcp_{name}":
                if not await self._connect(name):
                    return []
                break
        return await super()._search_tools(query, limit, session)

    async def _call_discovered_tool(
        self, name: str, args: dict, session: Any, callback_context: Any,
    ) -> ToolOutput:
        name = str(name or "").strip()
        if name in self._get_discovered_tools(session):
            for service, server in tuple(self.pending.items()):
                if any(tool.name == name for tool in server.tools):
                    if not await self._connect(service):
                        message = {
                            "cn": f"MCP 暂不可用，请重新搜索工具或检查连接器设置：{service}",
                            "en": f"MCP unavailable. Search again or check the connector settings: {service}",
                        }
                        return ToolOutput(success=False, error=message[resolved_runtime_language()])
                    break
        # Core checks the searched schema fingerprint against the live card.
        return await super()._call_discovered_tool(name, args, session, callback_context)
