# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Inject the response/message-format section before each model call."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.common.context_keys import (
    JIUWENSWARM_CHANNEL_CONTEXT_KEY,
    JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY,
)
from jiuwenswarm.agents.harness.common.prompt.prompt_builder import (
    LocalSectionName,
    PromptPriority,
    _input_prompt,
    _output_prompt,
)
from jiuwenswarm.agents.harness.common.tools.file_delivery_policy import (
    is_send_file_enabled,
)
from jiuwenswarm.server.runtime.a2ui.prompt_instructions import (
    is_a2ui_browser_workflow_request,
)

logger = logging.getLogger(__name__)

A2UI_BROWSER_WORKFLOW_CONTEXT_KEY = "a2ui_browser_workflow"


class ResponsePromptRail(DeepAgentRail):
    """Inject stable input and output instruction sections."""

    priority = 5

    def __init__(self) -> None:
        super().__init__()
        self._agent = None
        self.system_prompt_builder = None
        self._runtime_channel: str | None = None

    def init(self, agent) -> None:
        self._agent = agent
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent) -> None:
        if self.system_prompt_builder is not None:
            self.system_prompt_builder.remove_section("message_sources_and_authority")
            self.system_prompt_builder.remove_section("response_delivery")
            self.system_prompt_builder.remove_section(LocalSectionName.A2UI)
        self.system_prompt_builder = None
        self._agent = None
        self._runtime_channel = None

    def set_channel(self, channel: str | None) -> None:
        value = str(channel or "").strip()
        self._runtime_channel = value or None

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        channel = self._resolve_channel(ctx)
        extra = getattr(ctx, "extra", None)
        if isinstance(extra, dict) and channel:
            extra[JIUWENSWARM_CHANNEL_CONTEXT_KEY] = channel
        if isinstance(extra, dict) and self._should_skip_a2ui(ctx):
            extra[JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY] = True
        if isinstance(extra, dict):
            inputs = getattr(ctx, "inputs", None)
            query = (
                inputs.get("query")
                if isinstance(inputs, dict)
                else getattr(inputs, "query", None)
            )
            extra[A2UI_BROWSER_WORKFLOW_CONTEXT_KEY] = (
                is_a2ui_browser_workflow_request(query)
            )

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        if self.system_prompt_builder is None:
            return

        # Core's persistent loop may not inherit the producer's context.
        from jiuwenswarm.common.config import turn_config_scope

        with turn_config_scope():
            self._prepare_response_sections(ctx)

    def _prepare_response_sections(self, ctx: AgentCallbackContext) -> None:
        from jiuwenswarm.server.runtime.a2ui.channel import is_a2ui_channel

        language = self.system_prompt_builder.language or "cn"
        channel = self._resolve_channel(ctx)
        send_file_enabled = False
        if channel:
            try:
                from jiuwenswarm.common.config import get_config

                send_file_enabled = (
                    is_send_file_enabled(get_config(), channel)
                    and self._has_send_file_tool(ctx)
                )
            except Exception:
                logger.exception(
                    "Failed to resolve file delivery policy: channel=%s",
                    channel,
                )
        builder = self.system_prompt_builder
        for name in ("response", "input", "output"):
            builder.remove_section(name)
        builder.add_section(_input_prompt(language))
        output = _output_prompt(
            language, send_file_enabled=send_file_enabled, render_svg=is_a2ui_channel(channel),
        )
        find_rail = getattr(self._agent, "find_rail_by_name", None)
        if builder.has_section("agent_role") and callable(find_rail) and find_rail("CodeAgentModeRail") is not None:
            for lang in output.content:
                output.content[lang] += (
                    "\nText you output outside of tool use is displayed to the user as "
                    "Github-flavored markdown in a terminal."
                )
        builder.add_section(output)
        self._sync_a2ui_prompt_section(
            channel,
            skip_a2ui=self._should_skip_a2ui(ctx),
            include_browser_workflows=self._is_browser_workflow(ctx),
            identity=(
                self._resolve_context_value(ctx, "request_id"),
                (
                    self._resolve_context_value(ctx, "conversation_id")
                    or self._resolve_context_value(ctx, "session_id")
                ),
            ),
        )

    @staticmethod
    def _has_send_file_tool(ctx: AgentCallbackContext) -> bool:
        """Allow delivery when the host has registered the tool for this request."""
        if ctx.extra.get("_finalizing_max_iterations"):
            return False
        tools = getattr(ctx.inputs, "tools", None) or ()
        if any(getattr(tool, "name", None) == "send_file_to_user" for tool in tools):
            return True
        manager = getattr(ctx.agent, "ability_manager", None)
        lookup = getattr(manager, "get", None)
        return callable(lookup) and lookup("send_file_to_user") is not None

    def _should_skip_a2ui(self, ctx: AgentCallbackContext) -> bool:
        inputs = getattr(ctx, "inputs", None)
        if (
            isinstance(inputs, dict)
            and inputs.get(JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY) is True
        ):
            return True
        if getattr(inputs, JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY, False) is True:
            return True

        run_extra = self._resolve_run_context_extra(ctx)
        if run_extra.get(JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY) is True:
            return True

        extra = getattr(ctx, "extra", None)
        return (
            isinstance(extra, dict)
            and extra.get(JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY) is True
        )

    def _resolve_channel(self, ctx: AgentCallbackContext) -> str | None:
        """Read the request channel from callback inputs when available."""
        inputs = getattr(ctx, "inputs", None)
        if isinstance(inputs, dict):
            value = inputs.get("channel")
            if value is not None:
                return str(value)
        else:
            value = getattr(inputs, "channel", None)
            if value is not None:
                return str(value)

        run_extra = self._resolve_run_context_extra(ctx)
        value = run_extra.get(JIUWENSWARM_CHANNEL_CONTEXT_KEY)
        if value is not None:
            return str(value)

        extra = getattr(ctx, "extra", None)
        if isinstance(extra, dict):
            value = extra.get(JIUWENSWARM_CHANNEL_CONTEXT_KEY)
            if value is not None:
                return str(value)

        if self._runtime_channel is not None:
            return self._runtime_channel

        return None

    @staticmethod
    def _resolve_run_context_extra(ctx: AgentCallbackContext) -> Mapping[str, object]:
        """Read SDK-preserved metadata for the current invocation."""
        inputs = getattr(ctx, "inputs", None)
        if isinstance(inputs, Mapping):
            run_context = inputs.get("run_context")
        else:
            run_context = getattr(inputs, "run_context", None)

        callback_extra = getattr(ctx, "extra", None)
        if run_context is None and isinstance(callback_extra, Mapping):
            run_context = callback_extra.get("run_context")

        if isinstance(run_context, Mapping):
            run_extra = run_context.get("extra")
        else:
            run_extra = getattr(run_context, "extra", None)
        return run_extra if isinstance(run_extra, Mapping) else {}

    @staticmethod
    def _resolve_context_value(ctx: AgentCallbackContext, key: str) -> str | None:
        for source in (getattr(ctx, "inputs", None), getattr(ctx, "extra", None)):
            value = source.get(key) if isinstance(source, dict) else getattr(source, key, None)
            if value is not None and str(value).strip():
                return str(value)
        return None

    def _is_browser_workflow(self, ctx: AgentCallbackContext) -> bool:
        extra = getattr(ctx, "extra", None)
        if isinstance(extra, dict) and A2UI_BROWSER_WORKFLOW_CONTEXT_KEY in extra:
            return extra[A2UI_BROWSER_WORKFLOW_CONTEXT_KEY] is True

        inputs = getattr(ctx, "inputs", None)
        query = inputs.get("query") if isinstance(inputs, dict) else getattr(inputs, "query", None)
        return is_a2ui_browser_workflow_request(query)

    def _sync_a2ui_prompt_section(
        self,
        channel: str | None,
        *,
        skip_a2ui: bool = False,
        include_browser_workflows: bool = False,
        identity: tuple[str | None, str | None] = (None, None),
    ) -> None:
        """Inject or remove the A2UI prompt section from runtime config."""
        if self.system_prompt_builder is None:
            return

        request_id, conversation_id = identity
        try:
            from jiuwenswarm.server.runtime.a2ui.channel import is_a2ui_channel
            is_web_channel = is_a2ui_channel(channel)
            enabled = None
            if is_web_channel and not skip_a2ui:
                from jiuwenswarm.server.runtime.a2ui.config import get_current_a2ui_config

                enabled = get_current_a2ui_config().enabled
            injected = enabled is True

            if not injected:
                self.system_prompt_builder.remove_section(LocalSectionName.A2UI)
            else:
                from jiuwenswarm.server.runtime.a2ui.runtime.prompt import build_a2ui_prompt_section

                self.system_prompt_builder.add_section(
                    PromptSection(
                        name=LocalSectionName.A2UI,
                        content={
                            "cn": build_a2ui_prompt_section(
                                "cn",
                                include_browser_workflows=include_browser_workflows,
                            ),
                            "en": build_a2ui_prompt_section(
                                "en",
                                include_browser_workflows=include_browser_workflows,
                            ),
                        },
                        priority=PromptPriority.A2UI,
                    )
                )

            logger.info(
                "A2UI prompt decision: request_id=%s conversation_id=%s "
                "channel=%s enabled=%s injected=%s browser_workflows=%s skip_a2ui=%s",
                request_id or "-",
                conversation_id or "-",
                channel or "-",
                enabled,
                injected,
                include_browser_workflows if injected else False,
                skip_a2ui,
            )
        except Exception:
            logger.exception(
                "Failed to sync A2UI prompt section: request_id=%s "
                "conversation_id=%s channel=%s",
                request_id or "-",
                conversation_id or "-",
                channel or "-",
            )
            self.system_prompt_builder.remove_section(LocalSectionName.A2UI)
