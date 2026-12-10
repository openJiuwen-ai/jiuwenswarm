"""Bind session sub-agent contributions from installed system extensions."""

from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import dataclass, field, replace
from typing import Any

from openjiuwen.core.events import Event, SessionContext
from openjiuwen.core.single_agent.rail.base import AgentRail
from openjiuwen.harness.rails.subagent import SubagentRail
from openjiuwen.harness.schema.config import SubAgentConfig
from openjiuwen.harness.schema.extension_spec import PluginSpec, PromptSectionSpec

from jiuwenswarm.agents.harness.common.rails.subagent_tool_activity_rail import SubagentToolActivityRail

from .event_types.matching import match_pattern_subset

SUBAGENT_CONTRIBUTIONS = "agent.subagents.collect"
logger = logging.getLogger(__name__)
_ACTIVE_RAILS = weakref.WeakSet()


@dataclass(frozen=True, slots=True)
class SubagentContext:
    """The current agent's resolved model and configuration-independent context."""

    model: Any = field(repr=False)
    language: str
    browser_available: bool


@dataclass(frozen=True, slots=True)
class SubagentContribution:
    """Resources contributed together for one sub-agent dispatch surface."""

    package_id: str
    revision: tuple
    config: SubAgentConfig | None
    parent_rail: AgentRail | None = None
    guidance: str = ""
    synchronous: bool = False
    managed_cancellation: bool = False


async def _empty_contributions(event, ops, next_handler):
    return ()


def register_subagent_contribution_event(bus) -> None:
    bus.register_event_type(
        SUBAGENT_CONTRIBUTIONS,
        match_pattern_subset,
        _empty_contributions,
        input_validator=lambda value: isinstance(value, SubagentContext),
        output_validator=lambda value: isinstance(value, tuple) and all(
            isinstance(item, SubagentContribution) for item in value
        ),
    )


@dataclass(slots=True)
class _Binding:
    contribution: SubagentContribution
    model: Any = field(repr=False)
    records: list = field(default_factory=list)
    tasks: set[asyncio.Task] = field(default_factory=set)


class PluginSubagentRail(AgentRail):
    """Reconcile plugin-provided sub-agents before a new invocation can delegate."""

    priority = 1

    def __init__(self):
        self.agent = None
        self._bindings: dict[str, _Binding] = {}
        self._lock = asyncio.Lock()
        self._synchronous_names: set[str] = set()

    def init(self, agent):
        self.agent = agent
        _ACTIVE_RAILS.add(self)

    def binding_for(self, name: str) -> _Binding | None:
        return next((
            binding for binding in self._bindings.values()
            if binding.contribution.config and binding.contribution.config.agent_card.name == name
        ), None)

    def handles_cancellation(self, name: str) -> bool:
        binding = self.binding_for(name)
        return binding is not None and binding.contribution.managed_cancellation

    async def detach_package(self, package_id: str) -> None:
        """Unload the package from this agent and update its dispatch routes."""
        async with self._lock:
            if package_id in self._bindings:
                await self._detach(package_id)
                self._refresh_dispatch()

    async def before_invoke(self, ctx):
        if self.agent is None or ctx.agent is not self.agent or ctx.session is None:
            return
        from .assembly import get_extension_bus

        bus = get_extension_bus()
        if bus is None:
            return
        async with self._lock:
            config = self.agent.deep_config
            if config is None:
                return
            language = self.agent.system_prompt_builder.language or "cn"
            browser_available = any(
                getattr(getattr(item, "agent_card", None) or getattr(item, "card", None), "name", "") == "browser_agent"
                for item in config.subagents or []
            )
            try:
                contributions = await bus.trigger(
                    Event(SUBAGENT_CONTRIBUTIONS, SubagentContext(config.model, language, browser_available)),
                    SessionContext(session_id=ctx.session.get_session_id()),
                )
            except Exception:
                logger.warning("Could not collect sub-agent contributions", exc_info=True)
                return
            wanted = {item.package_id: item for item in contributions}
            for package_id, binding in tuple(self._bindings.items()):
                item = wanted.get(package_id)
                if item is None or binding.contribution.revision != item.revision or binding.model is not config.model:
                    await self._detach(package_id)
            for key, item in wanted.items():
                if key not in self._bindings:
                    await self._attach(key, item, config.model, language)
            self._refresh_dispatch()

    async def _attach(self, key, item, model, language):
        binding = _Binding(item, model)
        self._bindings[key] = binding
        try:
            if item.parent_rail is not None:
                binding.records.append(await self.agent.load_plugin_ability(rails=item.parent_rail))
            if item.config is not None:
                config = replace(item.config, rails=[*(item.config.rails or ()), SubagentToolActivityRail()])
                binding.records.append(await self.agent.load_subagent_config(config))
            if item.guidance:
                prompt = PromptSectionSpec(name=f"{key}.subagent_guidance", content={language: item.guidance})
                binding.records.append(await self.agent.load_plugin_spec(PluginSpec(id=key, prompt_sections=[prompt])))
        except (Exception, asyncio.CancelledError) as error:
            await self._detach(key)
            if isinstance(error, asyncio.CancelledError):
                raise
            logger.warning("Could not attach sub-agent from %s", key, exc_info=True)

    async def _detach(self, key):
        binding = self._bindings[key]
        tasks = [task for task in binding.tasks if not task.done() and task is not asyncio.current_task()]
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        while binding.records:
            await self.agent.unload_extension(binding.records[-1])
            binding.records.pop()
        self._bindings.pop(key)

    def _refresh_dispatch(self):
        rails = self.agent.find_rails_by_type((SubagentRail,))
        names = set()
        for binding in self._bindings.values():
            item = binding.contribution
            if item.synchronous and item.config is not None:
                names.add(item.config.agent_card.name)
        # Update the synchronous route independently of an optional runtime-spawn route.
        for rail in rails:
            if names or self._synchronous_names:
                rail.synchronous_subagent_types = (
                    rail.synchronous_subagent_types - self._synchronous_names | names
                )
                rail.refresh_available_agents(self.agent)
        self._synchronous_names = names


async def detach_plugin_subagents(package_id: str) -> None:
    """Remove a package's live contributions before the installed files are released."""
    for rail in tuple(_ACTIVE_RAILS):
        await rail.detach_package(package_id)


def contribution_binding(agent, name: str) -> _Binding | None:
    """Find the plugin owning a delegation on the given parent agent."""
    find_rails = getattr(agent, "find_rails_by_type", None)
    if find_rails is None:
        return None
    for rail in find_rails((PluginSubagentRail,)):
        binding = rail.binding_for(name)
        if binding is not None:
            return binding
    return None
