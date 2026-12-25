# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Code-mode TaskPlanningRail with CC-aligned todo tools and reminders."""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass, field

from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
from openjiuwen.harness.prompts.prompt_attachment_manager import PromptAttachmentKind
from openjiuwen.harness.rails.task_planning_rail import TaskPlanningRail
from openjiuwen.harness.schema.task import TodoItem, TodoStatus
from openjiuwen.harness.tools.todo import TodoTool
from openjiuwen.harness.workspace.workspace import WorkspaceNode

from jiuwenswarm.agents.harness.code.tools.code_todo_tools import (
    CodeTodoCreateTool,
    CodeTodoGetTool,
    CodeTodoListTool,
    CodeTodoModifyTool,
)
from jiuwenswarm.agents.harness.common.rails.ask_user_rail import ASK_USER_SKIPPED_RESUME_KEY
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import (
    TodoCloseGate,
    register_todo_close_nudge,
    todo_close_nudge_feedback,
)
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped
from jiuwenswarm.agents.harness.common.tools.todo_resume import (
    filter_todos_for_execution,
    get_todo_generation_token,
)

_TASK_REMINDER_SECTION = "task_reminder"
_TASK_REMINDER_KIND = PromptAttachmentKind.TODO_REMINDER
_TASK_REMINDER_SOURCE = "jiuwenswarm.code_task_planning.task_reminder"
_TASK_REMINDER_TURNS_SINCE_MANAGEMENT = 10
_TASK_REMINDER_TURNS_BETWEEN_REMINDERS = 10
_MAX_TRACKED_TASK_REMINDER_SESSIONS = 1000
_ASK_RESUME_CLOSE_KEY = "_code_ask_resume_close"
_ASK_RESUME_NUDGE_FEEDBACK = (
    "[TODO_CLOSE_REQUIRED] The user skipped the question and the current task is still in progress. "
    "Continue the original task with the tools available in the current mode only when the available "
    "information is sufficient, and state the assumptions used. If the missing answer is required to "
    "determine scope, implementation, data structure, acceptance criteria, or authorization, do not "
    "use a default: keep the actual todo status, tell the user what information is missing in your "
    "final answer, and end the turn. Update the todo only after doing the work. "
    "The previous text was not delivered. Give a complete answer when ready."
)


@dataclass
class _AskResumeClose:
    gate: TodoCloseGate = field(default_factory=lambda: TodoCloseGate("todo_modify"))
    can_nudge: bool = False


class CodeTaskPlanningRail(TaskPlanningRail):
    """Register code-mode todo tools.

    - Uses CodeTodo* tool classes (shorter descriptions, coarse-milestone guidance).
    - Skips the openjiuwen static todo system section.
    - Adds a task_reminder prompt attachment only when todo management
      has been absent for several model turns.
    """

    def __init__(
        self,
        *args,
        task_reminder_turns_since_management: int = _TASK_REMINDER_TURNS_SINCE_MANAGEMENT,
        task_reminder_turns_between_reminders: int = _TASK_REMINDER_TURNS_BETWEEN_REMINDERS,
        max_tracked_task_reminder_sessions: int = _MAX_TRACKED_TASK_REMINDER_SESSIONS,
        **kwargs,
    ) -> None:
        # Force-off parent progress_repeat: code idle reminders use attachment
        # task_reminder. Not gated by react.task_planning / TODO_PROGRESS_REPEAT.
        # Advance still uses parent schedule + inject (called below).
        kwargs["enable_progress_repeat"] = False
        super().__init__(*args, **kwargs)
        self._deep_agent = None
        self.task_reminder_turns_since_management = task_reminder_turns_since_management
        self.task_reminder_turns_between_reminders = task_reminder_turns_between_reminders
        self.max_tracked_task_reminder_sessions = max(1, max_tracked_task_reminder_sessions)
        self._turns_since_task_management: dict[str, int] = {}
        self._turns_since_task_reminder: dict[str, int] = {}
        self._tracked_task_reminder_sessions: list[str] = []

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """Refresh the task reminder and prepare the skipped-question guard.

        Code mode intentionally avoids the parent rail's static todo prompt
        section. It still preserves the parent's model-selection behavior: 
        when the model has gone many turns without using todo tools, add one
        runtime prompt attachment that reminds it of the task tools and includes
        current todos.
        """
        await self._inject_pending_todo_reminder(ctx)
        await self._switch_model_if_needed(ctx)
        await self._refresh_task_reminder(ctx)
        await self._arm_ask_resume_close_gate(ctx)

    async def _refresh_task_reminder(self, ctx: AgentCallbackContext) -> None:
        session_id = self._session_id(ctx)
        manager = getattr(getattr(ctx, "agent", None), "prompt_attachment_manager", None)
        if not session_id or manager is None or self._find_todo_tool() is None:
            return

        self._track_task_reminder_session(session_id)
        turns_since_management = self._turns_since_task_management.get(session_id, 0) + 1
        turns_since_reminder = self._turns_since_task_reminder.get(session_id, 0) + 1
        self._turns_since_task_management[session_id] = turns_since_management
        self._turns_since_task_reminder[session_id] = turns_since_reminder

        should_remind = (
            turns_since_management >= self.task_reminder_turns_since_management
            and turns_since_reminder >= self.task_reminder_turns_between_reminders
        )
        if not should_remind:
            await self._clear_task_reminder_attachment(manager, session_id)
            return

        todos = await self._load_fresh_todos(session_id)
        content = self._build_task_reminder_content(todos)
        await manager.add_section(
            session_id=session_id,
            section=_TASK_REMINDER_SECTION,
            kind=_TASK_REMINDER_KIND,
            content=content,
            priority=60,
            source=_TASK_REMINDER_SOURCE,
            metadata={"item_count": len(todos)},
            content_kind="text/markdown",
        )
        self._turns_since_task_reminder[session_id] = 0

    async def _arm_ask_resume_close_gate(self, ctx: AgentCallbackContext) -> None:
        run_extra = getattr(ctx.extra.get("run_context"), "extra", None)
        close = ctx.extra.get(_ASK_RESUME_CLOSE_KEY)
        if (
            close is None and isinstance(run_extra, dict)
            and run_extra.pop(ASK_USER_SKIPPED_RESUME_KEY, False)
        ):
            close = _AskResumeClose()
            # Model/tool hooks share the inner ReAct invoke's extra. DeepAgent's after_invoke sees its own context.
            ctx.extra[_ASK_RESUME_CLOSE_KEY] = close
        if close is None:
            return
        close.can_nudge = False
        session_id = self._session_id(ctx)
        if not close.gate.used and session_id and self._can_nudge_after_ask_resume(ctx):
            # 恢复轮可能尚未写过待办。直接读取跳过前已经持久化的当前任务。
            todos = await self._load_fresh_todos(session_id)
            current_todos = filter_todos_for_execution(todos, get_todo_generation_token(ctx.session))
            close.can_nudge = any(todo.status == TodoStatus.IN_PROGRESS for todo in current_todos)
        await close.gate.arm(ctx.session, can_nudge=close.can_nudge)

    def _can_nudge_after_ask_resume(self, ctx: AgentCallbackContext) -> bool:
        if ctx.session is None:
            return False
        if (
            ctx.exception is not None or ctx.has_force_finish_request
            or ctx.session.get_state(INTERRUPTION_KEY)
        ):
            return False
        if self._deep_agent is not None and self._deep_agent.load_state(ctx.session).plan_mode.mode == "plan":
            return False
        # plan 模式和工具禁用场景不会暴露 todo_modify；尊重最终发给模型的工具清单。
        if not any(getattr(tool, "name", "") == "todo_modify" for tool in (getattr(ctx.inputs, "tools", None) or [])):
            return False
        iteration = getattr(ctx.inputs, "react_iteration", 0)
        # The pinned core exposes the effective inner ReAct budget through its config only.
        config = getattr(ctx.agent, "_config", None)
        limit = getattr(config, "max_iterations", 0)
        hard_limit = getattr(config, "max_iterations_hard_limit", None)
        if not isinstance(limit, int) or limit <= 0:
            return False
        if isinstance(hard_limit, int) and hard_limit > 0:
            limit = min(limit, hard_limit)
        # 留出后续工具执行和最终回复的轮次。
        return 0 < iteration <= limit - 2

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        close = ctx.extra.get(_ASK_RESUME_CLOSE_KEY)
        if close is None:
            await super().after_model_call(ctx)
            return
        dropped = False
        try:
            await super().after_model_call(ctx)
            response = getattr(ctx.inputs, "response", None)
            dropped = close.gate.attach(
                response, can_nudge=close.can_nudge and self._can_nudge_after_ask_resume(ctx),
            )
            if dropped:
                register_todo_close_nudge(ctx, response.tool_calls[0], _ASK_RESUME_NUDGE_FEEDBACK)
        finally:
            await close.gate.finish(ctx.session, dropped=dropped)

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        result = todo_close_nudge_feedback(ctx)
        if result is None:
            await super().before_tool_call(ctx)
            return
        mark_skipped(ctx)
        ctx.inputs.tool_result = result
        ctx.inputs.tool_msg = ToolMessage(content=result, tool_call_id=ctx.inputs.tool_call.id)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        if todo_close_nudge_feedback(ctx, consume=True) is not None:
            return
        await super().after_tool_call(ctx)

        if not self._is_todo_tool_call(ctx):
            return

        session_id = self._session_id(ctx)
        manager = getattr(getattr(ctx, "agent", None), "prompt_attachment_manager", None)
        if not session_id:
            return

        self._turns_since_task_management[session_id] = 0
        if manager is not None:
            await self._clear_task_reminder_attachment(manager, session_id)

    async def _sync_plan_from_todos(self, ctx: AgentCallbackContext) -> None:
        if self._deep_agent is not None and ctx.agent is not self._deep_agent:
            # 工具回调运行在 ReActAgent 上，TaskPlan 属于装配 rail 的 DeepAgent。
            ctx = copy(ctx)
            ctx.agent = self._deep_agent
        await super()._sync_plan_from_todos(ctx)

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        session_id = self._session_id(ctx)
        try:
            await super().after_invoke(ctx)
        finally:
            if session_id:
                self._clear_task_reminder_session_state(session_id)

    def init(self, agent) -> None:
        """Register CC-aligned todo tools on the agent."""
        from openjiuwen.harness.deep_agent import DeepAgent

        if not (
            isinstance(agent, DeepAgent)
            and agent.deep_config
            and hasattr(agent, "ability_manager")
        ):
            return

        self._deep_agent = agent
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)

        if not self.sys_operation:
            self.set_sys_operation(agent.deep_config.sys_operation)
        if not self.workspace:
            self.set_workspace(agent.deep_config.workspace)

        workspace_dir = str(self.workspace.get_node_path(WorkspaceNode.TODO))
        agent_id = getattr(getattr(agent, "card", None), "id", None)

        tool_configs: list[tuple[type, bool]] = [
            (CodeTodoCreateTool, False),
            (CodeTodoListTool, False),
            (CodeTodoGetTool, False),
            (CodeTodoModifyTool, False),
        ]

        existing_tools: list[TodoTool] = []
        for ability in agent.ability_manager.list():
            if isinstance(ability, ToolCard):
                tool_instance = Runner.resource_mgr.get_tool(tool_id=ability.id)
                if tool_instance:
                    for index, (tool_class, found) in enumerate(tool_configs):
                        if isinstance(tool_instance, tool_class):
                            tool_configs[index] = (tool_class, True)
                            existing_tools.append(tool_instance)
                            break

        tools = list(existing_tools)
        try:
            for tool_class, found in tool_configs:
                if not found:
                    new_tool = tool_class(
                        self.sys_operation,
                        workspace_dir,
                        "en",
                        agent_id,
                    )
                    # Unified registration (mirrors the parent TaskPlanningRail):
                    # add_ability qualifies the stateful tool id to
                    # ``{name}_{owner_id}`` and lets teardown_tools drop it at
                    # round-end, instead of leaking a bare id that refresh-warns
                    # on the next native rebuild.
                    agent.ability_manager.add_ability(new_tool.card, new_tool)
                    tools.append(new_tool)
            self.tools = tools
        except Exception as exc:
            logger.warning(
                "CodeTaskPlanningRail: failed to add tool, error: %s", exc
            )

    @staticmethod
    def _session_id(ctx: AgentCallbackContext) -> str | None:
        session = getattr(ctx, "session", None)
        if session is not None and hasattr(session, "get_session_id"):
            return session.get_session_id()
        return None

    @staticmethod
    def _is_todo_tool_call(ctx: AgentCallbackContext) -> bool:
        inputs = getattr(ctx, "inputs", None)
        if isinstance(inputs, ToolCallInputs):
            tool_name = inputs.tool_name
        else:
            tool_name = getattr(inputs, "tool_name", "")
        return bool(tool_name and str(tool_name).startswith("todo_"))

    @staticmethod
    async def _clear_task_reminder_attachment(manager, session_id: str) -> None:
        try:
            await manager.clear_section(
                session_id=session_id,
                section=_TASK_REMINDER_SECTION,
            )
        except Exception:
            logger.debug("CodeTaskPlanningRail: failed to clear task reminder")

    async def _switch_model_if_needed(self, ctx: AgentCallbackContext) -> None:
        if not self._model_selection:
            return

        if self._default_llm is None:
            self._default_llm = getattr(ctx.agent, "_llm", None)

        selected_model_id = await self._get_fresh_in_progress_model_id(ctx)
        if selected_model_id and selected_model_id in self._model_id_to_model:
            target_model = self._model_id_to_model[selected_model_id]
        else:
            target_model = self._default_llm

        if target_model is not None:
            # Gap: set_llm does not sync compressor models. Production constructs
            # this rail without model_selection, so this branch is unreachable.
            # When model_selection is wired, call sync_agent_compressor_models
            # (same as ModelRoutingRail). Upstream TaskPlanningRail has the same gap.
            ctx.agent.set_llm(target_model)
            ctx.agent.config.model_name = target_model.model_config.model_name
            logger.debug(
                "CodeTaskPlanningRail: switched to model_id=%s", selected_model_id
            )

    def _track_task_reminder_session(self, session_id: str) -> None:
        if session_id in self._tracked_task_reminder_sessions:
            self._tracked_task_reminder_sessions.remove(session_id)
        self._tracked_task_reminder_sessions.append(session_id)

        while len(self._tracked_task_reminder_sessions) > self.max_tracked_task_reminder_sessions:
            evicted_session_id = self._tracked_task_reminder_sessions.pop(0)
            self._clear_task_reminder_session_state(evicted_session_id)

    def _clear_task_reminder_session_state(self, session_id: str) -> None:
        self._turns_since_task_management.pop(session_id, None)
        self._turns_since_task_reminder.pop(session_id, None)
        if session_id in self._tracked_task_reminder_sessions:
            self._tracked_task_reminder_sessions.remove(session_id)

    async def _get_fresh_in_progress_model_id(
        self,
        ctx: AgentCallbackContext,
    ) -> str | None:
        """Return selected_model_id from freshly loaded todos."""
        session_id = self._session_id(ctx)
        if session_id is None:
            return None

        todos = await self._load_fresh_todos(session_id)
        for todo in todos:
            if todo.status == TodoStatus.IN_PROGRESS:
                return todo.selected_model_id
        return None

    async def _load_fresh_todos(self, session_id: str) -> list[TodoItem]:
        tool = self._find_todo_tool()
        if tool is None:
            return []

        try:
            todos = await tool.load_todos(session_id)
        except Exception:
            logger.debug("CodeTaskPlanningRail: failed to load fresh todos")
            return []

        self._todos_cache[session_id] = todos
        return todos

    @staticmethod
    def _build_task_reminder_content(todos: list[TodoItem]) -> str:
        message = (
            "The task tools haven't been used recently. If you're working on "
            "tasks that would benefit from tracking progress, consider using "
            "todo_create to add new tasks and todo_modify to update task status "
            "(set to in_progress when starting, completed when done). Also "
            "consider cleaning up the task list if it has become stale. Only "
            "use these if relevant to the current work. This is just a gentle "
            "reminder - ignore if not applicable. Make sure that you NEVER "
            "mention this reminder to the user"
        )
        if not todos:
            return message

        task_items = []
        for todo in todos:
            status = todo.status.value if hasattr(todo.status, "value") else str(todo.status)
            task_items.append(f"#{todo.id}. [{status}] {todo.content}")
        return f"{message}\n\nHere are the existing tasks:\n\n" + "\n".join(task_items)
