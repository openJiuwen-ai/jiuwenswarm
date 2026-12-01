# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Work and Code Agent Memory Rail for the stable DeepAgent lifecycle."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
from openjiuwen.core.common.exception.errors import BaseError
from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.tool.base import ToolCard
from openjiuwen.core.foundation.tool.function.function import LocalFunction
from openjiuwen.core.memory.external.provider import MemoryProvider
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.prompts.builder import PromptSection
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentKind
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.memory.external_memory_rail import ExternalMemoryRail


@dataclass
class _Owner:
    agent: Any
    tools: dict[str, ToolCard] = field(default_factory=dict)


class BundledMemoryRail(ExternalMemoryRail):
    """Register the host-bound provider and own its prompt attachments and writes."""

    # 召回在每轮 before_invoke 完成，恢复基类空钩子，避免每次模型调用再次召回。
    before_model_call = DeepAgentRail.before_model_call

    priority = 75
    PREFETCH_TIMEOUT = 6.0
    SYNC_TIMEOUT = 130.0

    def __init__(
        self, provider: MemoryProvider, *, user_id: str = "__default__",
        scope_id: str = "__default__", agent_id: str = "jiuwenswarm",
        session_id: str = "", scene: str, session_end_extract: bool = False,
    ) -> None:
        super().__init__(provider, user_id=user_id, scope_id=scope_id, session_id=session_id)
        self._writes_turns = scene == "agent"
        self._session_end_extract = self._writes_turns and session_end_extract
        self._identity = {
            "user_id": user_id, "scope_id": scope_id, "agent_id": agent_id, "session_id": session_id,
        }
        self._owners: dict[int, _Owner] = {}
        self._closed = False
        self._source = f"jiuwenswarm.agent_memory.{id(self):x}"
        self._static_section = f"{self._source}.tools"
        self._context_section = f"{self._source}.recall"
        self._init_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._write: asyncio.Task | None = None
        self._cleanup: set[asyncio.Task] = set()

    def init(self, agent: Any) -> None:
        if id(agent) in self._owners:
            return
        owner = _Owner(agent)
        self._owners[id(agent)] = owner
        try:
            if not self._provider.is_available():
                raise RuntimeError("Agent Memory provider is unavailable")
            self._register_tools(owner)
            builder = getattr(agent, "system_prompt_builder", None)
            if builder is not None:
                language = getattr(builder, "language", "cn")
                builder.add_section(PromptSection(
                    name=self._static_section,
                    content={language: self._provider.system_prompt_block()},
                    priority=55, category="memory",
                ))
        except Exception:
            self.uninit(agent)
            raise

    def _register_tools(self, owner: _Owner) -> None:
        for schema in self._provider.get_tool_schemas():
            name = schema.get("name") if isinstance(schema, dict) else None
            if not isinstance(name, str) or not name.strip():
                logger.warning("[BundledMemoryRail] skipping tool schema without a name")
                continue
            card = ToolCard(id=f"{self._source}.{id(owner.agent):x}.{name}", name=name,
                            description=schema.get("description", ""),
                            input_params=schema.get("parameters", {}))

            def bind_tool(tool_name: str):
                async def call(**kwargs):
                    if self._owners.get(id(owner.agent)) is not owner or not await self._initialize():
                        return {"error": "Agent Memory unavailable", "success": False}
                    result = await self._provider.handle_tool_call(tool_name, kwargs)
                    try:
                        return json.loads(result)
                    except (TypeError, ValueError):
                        return result
                return call

            result = owner.agent.ability_manager.add_ability(card, LocalFunction(card=card, func=bind_tool(name)))
            if result.added:
                owner.tools[name] = card

    def _owner(self, ctx: Any) -> _Owner | None:
        agent = getattr(ctx, "agent", None)
        owner = self._owners.get(id(agent))
        if owner is not None:
            return owner
        # Model callbacks run on DeepAgent's inner ReActAgent.
        for candidate in self._owners.values():
            if agent is not None and agent is getattr(candidate.agent, "_react_agent", None):
                return candidate
        return None

    async def _initialize(self) -> bool:
        async with self._init_lock:
            if not self._owners:
                return False
            if self._initialized:
                return True
            try:
                if not self._provider.is_available():
                    return False
                await self._provider.initialize(**self._identity)
                self._initialized = True
                self._closed = False
            except (OSError, RuntimeError, ValueError, httpx.HTTPError) as exc:
                logger.warning("[BundledMemoryRail] initialize failed: %s", type(exc).__name__)
            return self._initialized

    async def before_invoke(self, ctx: Any) -> None:
        owner = self._owner(ctx)
        if owner is None:
            return
        manager = getattr(owner.agent, "prompt_attachment_manager", None)
        if manager is None:
            return
        session_id = manager.bind_context(ctx).session_id or getattr(ctx.inputs, "conversation_id", None)
        if not session_id:
            return
        state = ctx.session.get_state(INTERRUPTION_KEY) if ctx.session else None
        original = state.get("original_query") if isinstance(state, dict) else getattr(state, "original_query", "")
        query = original or self._resolve_user_text_for_memory(ctx)
        # The invoke's before/after callbacks share ctx. Other sessions can use
        # the same agent concurrently, so keep the turn off the owner object.
        ctx.extra[self._source] = query
        try:
            await manager.clear_section(session_id=session_id, section=self._context_section)
            if not query or not await self._initialize():
                return
            recalled = await asyncio.wait_for(
                self._provider.prefetch(query, top_k=5, background=self._is_background_run(ctx),
                                        **self._identity),
                timeout=self.PREFETCH_TIMEOUT,
            )
            if recalled and id(owner.agent) in self._owners:
                await manager.add_section(
                    session_id=session_id, section=self._context_section,
                    content=self._build_memory_context_block(recalled),
                    kind=PromptAttachmentKind.MEMORY, source=self._source, priority=55,
                    content_kind="text/markdown",
                )
        except (BaseError, OSError, RuntimeError, ValueError, httpx.HTTPError) as exc:
            logger.warning("[BundledMemoryRail] recall unavailable: %s", type(exc).__name__)

    async def after_invoke(self, ctx: Any) -> None:
        owner = self._owner(ctx)
        if owner is None or not self._writes_turns or not self._initialized:
            return
        if ctx.exception is not None or self._is_background_run(ctx):
            return
        result = getattr(ctx.inputs, "result", None)
        if isinstance(result, dict) and result.get("result_type") in {"interrupt", "error", "cancelled", "canceled"}:
            return
        query = ctx.extra.pop(self._source, "")
        output = self._extract_assistant_output(ctx)
        if query and output:
            # Bound outstanding background writes to one. A later turn applies
            # backpressure without holding up unrelated model calls.
            async with self._write_lock:
                await self.drain()
                if self._owners.get(id(owner.agent)) is owner:
                    self._write = asyncio.create_task(self._sync_turn(query, output))
                    self._write.add_done_callback(self._write_done)

    async def _sync_turn(self, query: str, output: str) -> None:
        await asyncio.wait_for(
            self._provider.sync_turn(query, output, **self._identity), timeout=self.SYNC_TIMEOUT,
        )

    def _write_done(self, task: asyncio.Task) -> None:
        if self._write is task:
            self._write = None
        if task.cancelled():
            logger.warning("[BundledMemoryRail] sync cancelled")
        else:
            error = task.exception()
            if error is not None:
                logger.warning("[BundledMemoryRail] sync failed: %s", type(error).__name__)

    async def drain(self) -> None:
        write = self._write
        if write is not None:
            # The completion callback consumes the independent writer's result.
            # Cancelling the waiting turn must still propagate to its caller.
            await asyncio.wait({write})

    def uninit(self, agent: Any) -> None:
        owner = self._owners.pop(id(agent), None)
        if owner is None:
            return
        for name, card in owner.tools.items():
            try:
                if agent.ability_manager.get(name) is card:
                    agent.ability_manager.remove_ability(name)
            except (BaseError, KeyError, RuntimeError) as exc:
                logger.warning("[BundledMemoryRail] tool cleanup failed: %s", type(exc).__name__)
        builder = getattr(agent, "system_prompt_builder", None)
        if builder is not None:
            try:
                builder.remove_section(self._static_section)
            except (BaseError, KeyError, ValueError) as exc:
                logger.warning("[BundledMemoryRail] prompt cleanup failed: %s", type(exc).__name__)

        async def cleanup() -> None:
            manager = getattr(agent, "prompt_attachment_manager", None)
            if manager is not None and id(agent) not in self._owners:
                try:
                    await manager.clear_source(source=self._source)
                except (BaseError, OSError, RuntimeError, ValueError) as exc:
                    logger.warning(
                        "[BundledMemoryRail] attachment cleanup failed: %s", type(exc).__name__,
                    )
            if self._owners:
                return
            await self.drain()
            async with self._init_lock:
                # A hot reload may have mounted this same instance again.
                if self._owners or self._closed:
                    return
                try:
                    try:
                        if self._session_end_extract and self._initialized:
                            # JiuwenMemory 0.2.1 evolves the persisted bound scope.
                            # The core callback requires a messages argument.
                            await asyncio.wait_for(self._provider.on_session_end([]), timeout=self.SYNC_TIMEOUT)
                    finally:
                        await asyncio.wait_for(self._provider.shutdown(), timeout=10.0)
                except (OSError, RuntimeError, ValueError, httpx.HTTPError) as exc:
                    logger.warning("[BundledMemoryRail] shutdown failed: %s", type(exc).__name__)
                finally:
                    self._initialized = False
                    self._closed = True

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(cleanup())
        else:
            task = loop.create_task(cleanup())
            self._cleanup.add(task)
            task.add_done_callback(self._cleanup.discard)

    @property
    def attached_agents(self) -> tuple[Any, ...]:
        """Owners currently sharing this provider (for host config transitions)."""
        return tuple(owner.agent for owner in self._owners.values())

    async def aclose(self) -> None:
        """Detach all owners and drain writes before replacing this provider."""
        for agent in self.attached_agents:
            self.uninit(agent)
        await self.wait_closed()

    async def wait_closed(self) -> None:
        """Await scheduled cleanup without blocking the event-loop thread."""
        if self._cleanup:
            await asyncio.gather(*tuple(self._cleanup), return_exceptions=True)
        if not self._owners and not self._closed:
            # A failed or abandoned mount never had an owner to schedule uninit.
            async with self._init_lock:
                if not self._closed:
                    await self._provider.shutdown()
                    self._closed = True
