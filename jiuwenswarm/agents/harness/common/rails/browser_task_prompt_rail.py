# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Load-aware subagent prompt extension for browser / desktop delegation."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import TYPE_CHECKING

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.subagent import SubagentRail
from openjiuwen.harness.tools.subagent import TaskTool, build_subagent_tools, create_task_tool

from jiuwenswarm.agents.harness.common.cua_defaults import cua_model_rejects_images
from jiuwenswarm.agents.harness.common.prompt.browser_task_prompt import (
    build_browser_task_prompt,
)
from jiuwenswarm.agents.harness.common.prompt.cua_task_prompt import (
    build_cua_task_prompt,
    build_cua_unavailable_prompt,
)
from jiuwenswarm.agents.harness.common.rails.symphony.task_tool import SymphonyTaskTool, general_purpose_recipe
from jiuwenswarm.common.cua_config import is_cua_backend_available

if TYPE_CHECKING:
    from openjiuwen.harness.deep_agent import DeepAgent



try:
    from openjiuwen.harness.tools import is_free_search_enabled
except ImportError:  # Older SDKs may not export the availability helper.

    def is_free_search_enabled() -> bool:
        for name in ("FREE_SEARCH_DDG_ENABLED", "FREE_SEARCH_BING_ENABLED"):
            value = os.environ.get(name, "").strip().lower()
            if value in {"1", "true", "yes", "on", "enabled"}:
                return True
        return False


try:
    from openjiuwen.harness.tools import is_paid_search_enabled
except ImportError:

    def is_paid_search_enabled() -> bool:
        for name in ("BOCHA_API_KEY", "PERPLEXITY_API_KEY", "SERPER_API_KEY", "JINA_API_KEY"):
            if os.environ.get(name, "").strip():
                return True
        return False


class BrowserTaskPromptRail(SubagentRail):
    """Append browser / desktop routing policy for the mounted subagents."""

    def __init__(
        self,
        *,
        enable_async_subagent: bool = False,
        enable_subagent_runtime: bool = False,
        cua_agent_enabled: bool = False,
        symphony_tasks_enabled: Callable[[], bool] | None = None,
    ) -> None:
        self._cua_agent_enabled = cua_agent_enabled
        self._cua_backend_available = cua_agent_enabled and is_cua_backend_available()
        self._channel: str | None = None
        self._deep_agent: DeepAgent | None = None
        self._symphony_tasks_enabled = symphony_tasks_enabled
        self._ordinary_task_tool: TaskTool | None = None
        self._symphony_task_tool: SymphonyTaskTool | None = None
        super().__init__(
            enable_async_subagent=enable_async_subagent,
            enable_subagent_runtime=enable_subagent_runtime,
            task_prompt_extension=self._task_prompt_extension,
            # Both stay on the synchronous task_tool even when the persistent
            # subagent runtime is on: agent-core's TaskTool owns their explicit
            # resume handling (browser_result / cua_result payloads).
            synchronous_subagent_types={"browser_agent", "cua_agent"},
        )
        self.tools = None

    def init(self, agent: DeepAgent) -> None:
        # Model-call callbacks carry the inner ReActAgent as ``ctx.agent``; only
        # the DeepAgent handed to ``init`` exposes ``deep_config.subagents``.
        self._deep_agent = agent
        super().init(agent)
        self._ordinary_task_tool = next((tool for tool in self.tools or () if isinstance(tool, TaskTool)), None)
        self._sync_symphony_task_tool(agent)

    def uninit(self, agent: DeepAgent) -> None:
        graph_tool = self._symphony_task_tool
        if (
            graph_tool is not None and graph_tool.plan_only
            and agent.ability_manager.get("task_tool") is graph_tool.card
        ):
            agent.ability_manager.remove_ability("task_tool")
        super().uninit(agent)
        self._deep_agent = None
        self._ordinary_task_tool = None
        self._symphony_task_tool = None
        self.tools = None

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        await super().before_invoke(ctx)
        if self._deep_agent is not None and self._deep_agent is ctx.agent:
            if self._sync_symphony_task_tool(self._deep_agent):
                self._refresh_dispatch_membership(self._deep_agent)

    def refresh_available_agents(self, agent: DeepAgent) -> None:
        # The SDK event binder calls refresh (not init) after the first child binds.
        # Add only the missing family; reinitializing the rail would replace live tools.
        self._ensure_runtime_tools(agent)
        self._sync_symphony_task_tool(agent)
        self._refresh_dispatch_membership(agent)

    def _ensure_runtime_tools(self, agent: DeepAgent) -> None:
        if not self.enable_subagent_runtime or agent.ability_manager.get("subagent_spawn") is not None:
            return
        delegates, _ = self._partition_runtime_subagents(agent.deep_config.subagents or [])
        if not delegates:
            return
        self.tools = list(self.tools or ())
        for tool in build_subagent_tools(
            parent_agent=agent,
            language=agent.system_prompt_builder.language,
            available_agents=self._build_available_agents_description(delegates),
            agent_id=agent.card.id,
            allowed_subagent_types=self._subagent_names(delegates),
        ):
            if agent.ability_manager.get(tool.card.name) is None:
                agent.ability_manager.add_ability(tool.card, tool)
                self.tools.append(tool)

    def _refresh_dispatch_membership(self, agent: DeepAgent) -> None:
        # The SDK updates descriptions and allowlists in place. An empty spawn
        # allowlist bars new children without removing wait/close for live ones.
        super().refresh_available_agents(agent)
        graph_tool = self._symphony_task_tool
        if graph_tool is not None and not graph_tool.plan_only:
            graph_tool.describe(graph_tool.card.description)

    def _sync_symphony_task_tool(self, agent: DeepAgent) -> bool:
        enabled = bool(
            self._symphony_tasks_enabled
            and self._symphony_tasks_enabled()
            and agent.ability_manager.get("symphony_compose_graph") is not None
            and general_purpose_recipe(agent) is not None
        )
        delegates = agent.deep_config.subagents or []
        if self.enable_subagent_runtime:
            _, delegates = self._partition_runtime_subagents(delegates)
        elif self._ordinary_task_tool is None:
            # Outside persistent runtime mode the SDK owns ordinary/session registration.
            delegates = []
        graph_unchanged = enabled == (self._symphony_task_tool is not None)
        ordinary_unchanged = bool(delegates) == (self._ordinary_task_tool is not None)
        if graph_unchanged and ordinary_unchanged:
            return False

        previous = self._symphony_task_tool or self._ordinary_task_tool
        registered = agent.ability_manager.get("task_tool")
        if registered is not None and (previous is None or registered is not previous.card):
            return False

        base = self._ordinary_task_tool if delegates else None
        if base is None and (delegates or enabled):
            base = create_task_tool(
                parent_agent=agent,
                available_agents=self._build_available_agents_description(delegates),
                language=agent.system_prompt_builder.language,
                agent_id=agent.card.id,
                allowed_subagent_types=self._subagent_names(delegates),
            )[0]
        self._ordinary_task_tool = base if delegates else None
        self._symphony_task_tool = (
            SymphonyTaskTool(base, plan_only=not delegates) if enabled and base is not None else None
        )
        replacement = self._symphony_task_tool or self._ordinary_task_tool
        if registered is not None:
            agent.ability_manager.remove_ability("task_tool")
        self.tools = [tool for tool in self.tools or () if tool is not previous]
        if replacement is not None:
            agent.ability_manager.add_ability(replacement.card, replacement)
            # Leave the usual runtime subagent guidance in place for a graph-only tool.
            if self._ordinary_task_tool is not None:
                self.tools.append(replacement)
        return True

    def set_channel(self, channel: str | None) -> None:
        """Store the active runtime channel for this prompt rail."""
        value = str(channel or "").strip()
        self._channel = value or None

    def _task_prompt_extension(
        self,
        ctx: AgentCallbackContext,
        language: str,
    ) -> str | None:
        agent = self._deep_agent if self._deep_agent is not None else ctx.agent
        mounted = self._mounted_subagent_names(agent)
        has_browser = "browser_agent" in mounted
        # The adapter mounts cua_agent against the config default model; the
        # request model swapped in afterwards may still reject images.
        current_model = getattr(getattr(agent, "deep_config", None), "model", None)
        has_cua = "cua_agent" in mounted and not cua_model_rejects_images(current_model)
        sections: list[str] = []
        if has_browser:
            sections.append(
                build_browser_task_prompt(
                    language,
                    search_fallback_enabled=not is_paid_search_enabled() and not is_free_search_enabled(),
                )
            )
        if has_cua:
            sections.append(
                build_cua_task_prompt(language, browser_available=has_browser)
            )
        elif self._cua_agent_enabled:
            sections.append(
                build_cua_unavailable_prompt(language, backend_available=self._cua_backend_available)
            )
        if not sections:
            return None
        return "\n\n".join(sections)

    def _mounted_subagent_names(self, agent: object) -> set[str]:
        deep_config = getattr(agent, "deep_config", None)
        subagents = getattr(deep_config, "subagents", None) or []
        return {self._extract_agent_meta(spec)[0] for spec in subagents}


__all__ = ["BrowserTaskPromptRail"]
