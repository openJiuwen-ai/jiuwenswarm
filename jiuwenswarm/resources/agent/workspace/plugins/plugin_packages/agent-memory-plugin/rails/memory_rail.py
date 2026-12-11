"""Compose the host's existing memory Rails for this plugin mount."""

import asyncio
from collections.abc import Awaitable, Callable
from importlib import import_module
from logging import getLogger
from typing import Any

from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import (
    build_jiuwen_memory_rail,
    resolve_coding_memory_project_name,
)
from jiuwenswarm.agents.harness.common.memory.plugin import mutable_config, resolve_memory_plugin_options

logger = getLogger(__name__)
_WRITE_CLOSE_TIMEOUT = 10.0


def _work_lifecycle(base: type, unified_prompt: bool = False) -> type:
    from openjiuwen.harness.rails.memory.jiuwen_memory_rail import EXTERNAL_MEMORY_PREFETCH_SECTION

    class WorkPluginMemoryRail(base):
        _unified_memory_prompt = unified_prompt
        _closed = False

        async def prepare_provider(self) -> None:
            # Discarding an unused slot must never run end-of-session extraction.
            if not self._available or self._initialized or self._session_end_extract:
                return
            await self._provider.initialize(
                user_id=self._user_id, scope_id=self._scope_id,
                agent_id=self._agent_id, session_id=self._session_id,
            )
            self._initialized = True

        async def before_model_call(self, ctx: Any) -> None:
            if not unified_prompt and self._initialized and self._available:
                builder = self.system_prompt_builder
                if builder is not None and not builder.has_section(self._prompt_name):
                    self._sync_memory_prompt()
            await super().before_model_call(ctx)

        async def aclose(self, *, timeout: float = _WRITE_CLOSE_TIMEOUT, grace_timeout: float = 5.0) -> None:
            if self._closed:
                return
            self._closed = True
            deadline = asyncio.get_running_loop().time() + timeout
            try:
                drain = getattr(self, "drain_pending_syncs", None)
                if callable(drain):
                    await drain(timeout=timeout)
                elif self._sync_task is not None:
                    await asyncio.wait_for(self._sync_task, timeout=timeout)
            except TimeoutError:
                logger.warning("Agent Memory sync timed out during plugin close")
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            except Exception:
                logger.exception("Agent Memory turn sync failed during shutdown")
            finally:
                await self._close_provider(deadline)

        async def _close_provider(self, deadline: float) -> None:
            try:
                if self.attachment_manager is not None:
                    await self.attachment_manager.clear_source(source="agent_core.jiuwen_memory_rail")
            finally:
                try:
                    await self._extract_at_close(deadline)
                finally:
                    self._initialized = False
                    await self._provider.shutdown()

        async def _extract_at_close(self, deadline: float) -> None:
            if self._session_end_extract and self._initialized:
                try:
                    if asyncio.get_running_loop().time() < deadline:
                        async with asyncio.timeout_at(deadline):
                            await self._provider.on_session_end([])
                    else:
                        logger.warning("Agent Memory session extraction skipped after close budget expired")
                except TimeoutError:
                    logger.warning("Agent Memory session extraction timed out during plugin close")
                except Exception:
                    logger.exception("Agent Memory session extraction failed")

        def uninit(self, agent: Any) -> None:
            self._turn_buffer.clear()
            for name, card in self._owned_tool_cards.items():
                if agent.ability_manager.get(name) is card:
                    agent.ability_manager.remove_ability(name)
            self._owned_tool_cards.clear()
            if self.system_prompt_builder is not None:
                self.system_prompt_builder.remove_section(self._prompt_name)
                self.system_prompt_builder.remove_section(EXTERNAL_MEMORY_PREFETCH_SECTION)
                self.system_prompt_builder = None
            self.attachment_manager = None

    return WorkPluginMemoryRail


class _DocumentMemoryClose:
    """Apply the host's write budget to Core's shared Code and Team lifecycle."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._initialized = False
        self._closed = False
        self._write_close_deadline: float | None = None
        # Core's Team Rail owns its own background close task.
        self._document_close_task: asyncio.Task[None] | None = None
        self._write_drain_lock = asyncio.Lock()

    @property
    def closing(self) -> bool:
        return self._write_close_deadline is not None

    def _enqueue_write(self, write: Callable[[], Awaitable[None]]) -> None:
        if not self.closing and self.attached_agents:
            super()._enqueue_write(write)

    async def drain(self) -> None:
        if not self.closing and self.attached_agents:
            await super().drain()
            return
        # Multiple owners can unregister together and schedule overlapping Core cleanups.
        async with self._write_drain_lock:
            if not self.closing and self.attached_agents:
                return
            tasks = tuple(self._writes)
            if not tasks:
                return
            # Core also calls drain when the last owner unregisters directly.
            timeout = _WRITE_CLOSE_TIMEOUT
            if self._write_close_deadline is not None:
                timeout = max(0.0, self._write_close_deadline - asyncio.get_running_loop().time())
            _, pending = await asyncio.wait(tasks, timeout=timeout)
            if pending:
                logger.warning("Agent Memory plugin close timed out with %s unfinished writes", len(pending))
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

    async def aclose(self, *, timeout: float = _WRITE_CLOSE_TIMEOUT, grace_timeout: float = 5.0) -> None:
        task = self._document_close_task
        if task is None or task.done():
            if self._closed and not self.attached_agents:
                return
            self._write_close_deadline = asyncio.get_running_loop().time() + timeout
            task = self._document_close_task = asyncio.create_task(self._close_document_memory())
        await asyncio.shield(task)

    async def _close_document_memory(self) -> None:
        try:
            await super().aclose()
            if not self._closed:
                # A failed registration can leave a provider without an owner.
                await self.drain()
                await self._provider.shutdown()
                self._initialized = False
                self._closed = True
        finally:
            self._write_close_deadline = None


def _code_lifecycle(base: type, unified_prompt: bool = False) -> type:
    class CodePluginMemoryRail(_DocumentMemoryClose, base):
        _unified_memory_prompt = unified_prompt

        async def prepare_provider(self) -> None:
            await self._initialize()

    return CodePluginMemoryRail


def _team_lifecycle(base: type, enabled: Any) -> type:
    class TeamPluginMemoryRail(_DocumentMemoryClose, base):
        @property
        def closed(self) -> bool:
            """Whether this Rail has completed shutdown."""
            return self._closed

        def _active(self) -> bool:
            return not self.closed and not self.closing and enabled()

        def get_callbacks(self) -> dict:
            # The Team mount forwards before_invoke on the same turn it attaches us.
            return {event: callback for event, callback in super().get_callbacks().items()
                    if callback != self.before_invoke}

        async def _initialize(self) -> bool:
            return self._active() and await super()._initialize()

        async def before_model_call(self, ctx: Any) -> None:
            if self._active():
                await super().before_model_call(ctx)

        async def after_tool_call(self, ctx: Any) -> None:
            if self._active():
                await super().after_tool_call(ctx)

        def _submit_sources(self, sources: list) -> bool:
            return self._active() and super()._submit_sources(sources)

        async def on_task_accepted(self, event: Any) -> None:
            if self._active():
                await super().on_task_accepted(event)

    return TeamPluginMemoryRail


class MemoryRailFactory(DeepAgentRail):
    @classmethod
    def prepare_plugin_context(cls, runtime: Any) -> dict[str, Any]:
        runtime.require("memory_context")
        if set(runtime.options) - {"mode", "base_url", "api_key", "identity_org", "identity_user", "sdk"}:
            raise ValueError("Unknown Agent Memory plugin options")
        options = resolve_memory_plugin_options(runtime.host_config, runtime.package_config, runtime.options)
        import_module("jiuwen_memory_adapter.jiuwenswarm.agent_memory_provider")
        if runtime.profile == "code":
            from openjiuwen.harness.rails import JiuwenMemoryCodingRail

            if not callable(getattr(JiuwenMemoryCodingRail, "aclose", None)):
                raise ValueError("Installed agent-core does not support closing the Code memory Rail")
        if runtime.profile == "team":
            from openjiuwen.harness.rails import JiuwenTeamMemoryRail

            host = runtime.require("memory_context")
            if not host.team_binding or not callable(host.team_enabled):
                raise ValueError("Team memory requires host-bound coordinates and session selection")
            if not callable(getattr(JiuwenTeamMemoryRail, "aclose", None)):
                raise ValueError("Installed agent-core does not support closing the Team memory Rail")
        return options

    @classmethod
    def from_plugin_context(cls, *, params: dict[str, Any], context: Any) -> Any:
        runtime = context.extras["plugin_runtime"]
        host = runtime.require("memory_context")
        config = mutable_config(runtime.host_config)
        memory_config = config.setdefault("memory", {})
        memory_config.setdefault("builtin", {})["jiuwen"] = mutable_config(runtime.options)
        is_code = runtime.profile == "code"
        is_team = runtime.profile == "team"
        if is_team:
            def lifecycle(base: type) -> type:
                return _team_lifecycle(base, host.team_enabled)
        else:
            def lifecycle(base: type) -> type:
                wrap = _code_lifecycle if is_code else _work_lifecycle
                return wrap(base, host.unified_memory_prompt)
        rail = build_jiuwen_memory_rail(
            config,
            agent_name=host.agent_name,
            scene="team" if is_team else "code" if is_code else "agent",
            project=host.team_project if is_team else resolve_coding_memory_project_name(host.project_dir),
            shared_document_root=True,
            team_binding=host.team_binding if is_team else None,
            collective_agent=host.team_agent if is_team else "",
            wrap_rail_class=lifecycle,
        )
        if rail is None:
            raise RuntimeError("Agent Memory Rail could not be constructed")
        return runtime.register_resource(rail)
