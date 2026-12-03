"""Append selected skills exactly once per admitted user request."""
from __future__ import annotations

from dataclasses import asdict
from html import escape
import json
import platform
from typing import TYPE_CHECKING, Any

from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentKind

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn


def render_prompt_context(turn: UserTurn) -> str:
    """Keep event-prepared context in an attachment after the unchanged task."""
    if not turn.prepared_contexts and not turn.prepared_instruction_files:
        return ""
    context = {"blocks": [asdict(block) for block in turn.prepared_contexts or ()]}
    if turn.prepared_instruction_files is not None:
        context["instructionFiles"] = [asdict(item) for item in turn.prepared_instruction_files]
    return "Prompt context:\n" + json.dumps(context, ensure_ascii=False)


def render_skill(name: str, path: str, body: str) -> str:
    """Preserve the complete main document, including its YAML front matter."""
    return (
        f"<skill>\n<name>{escape(name)}</name>\n<path>{escape(path)}</path>\n"
        "The user selected this skill for the current task. Follow the instructions "
        "below when working on the user's request.\n\n"
        f"{body}\n</skill>"
    )


class MinimalAttachments(DeepAgentRail):
    """Keep skill material as ordinary user messages after the user task."""

    def __init__(self, *, cwd: str, shell: str, platform_name: str | None = None) -> None:
        super().__init__()
        self.request_id: str | None = None
        self.body = ""
        self._sent: set[str] = set()
        self.cwd = cwd
        self.shell = shell
        self.platform_name = platform_name or platform.system()
        self._manager = None

    def init(self, agent: Any) -> None:
        self._manager = agent.prompt_attachment_manager

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        await self._manager.bind_context(ctx).add_section(
            section="minimal.runtime",
            content=(f"Current working directory: {self.cwd}.\n"
                     f"Platform: {self.platform_name}.\nShell: {self.shell}."),
            kind=PromptAttachmentKind.RUNTIME,
            source="minimal",
        )

    def prepare(self, request_id: str, body: str) -> None:
        self.request_id = request_id
        self.body = body

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        if not self.request_id or not self.body or self.request_id in self._sent:
            return
        if ctx.context is None:
            raise RuntimeError("Minimal skill attachment requires a model context")
        await ctx.context.add_messages([UserMessage(content=self.body)])
        self._sent.add(self.request_id)
        # The adapter serializes requests for one session. Only the current
        # request needs a latch; past messages are retained by normal history.
        self._sent.intersection_update({self.request_id})
