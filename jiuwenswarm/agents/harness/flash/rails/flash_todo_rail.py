# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashTodoRail —— 统一 todo 工具的挂载 rail（原与 UnifiedTodoTool 同文件，拆分迁入）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Any, NamedTuple

from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.schema.task import TodoStatus
from openjiuwen.harness.tools.todo_store import (
    bind_todo_batch,
    prepare_todo_batch,
    reset_todo_binding,
    snapshot_from_result,
)

from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
    ROLLBACK_COUNT_EXTRA_KEY,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    is_todo_close_nudge,
)
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import round_hold_coordinator
from jiuwenswarm.agents.harness.flash.rails.flash_close_gate import FlashCloseGate
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped, was_skipped
from jiuwenswarm.agents.harness.common.tools.todo_resume import (
    is_persistent_todo,
    get_todo_generation_token,
    has_pending_step_resume,
    is_resume_user_query,
    remember_turn_user_query,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import get_turn_request
from jiuwenswarm.agents.harness.flash.rails.flash_task_plan import FlashTaskPlan
from jiuwenswarm.agents.harness.flash.prompt.content.todo import (
    _TODO_DISCIPLINE_CN,
    _TODO_DISCIPLINE_EN,
    _TODO_SECTION_PRIORITY,
)
from jiuwenswarm.agents.harness.flash.skill_selection.query import retrieval_text
from jiuwenswarm.agents.harness.flash.tools.flash_todo import (
    _UNIFIED_TODO_NAME,
    UnifiedTodoTool,
)
from jiuwenswarm.common.todo_snapshot import (
    format_todos_for_frontend,
    project_todo_snapshot,
    versioned_todo_output,
)
from jiuwenswarm.common.utils import get_agent_sessions_dir
from jiuwenswarm.server.runtime.agent_adapter.refusal_text_scrub import (
    RefusalScrubGate,
    is_canned_refusal_text,
)

from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_todo,
)

logger = logging.getLogger(__name__)

# 网关把 deepseek 的完成替换成这句时，正文往往只有 chat.final。
# 非 team 前端不渲染 chat.final，回答气泡是空的。命中后改写成可见正文。
# 文案之外还要求：无 reasoning、无缓存命中——真回答很少三项同时成立。
# 没有进行中的待办时，原文不会进 todo hold，要靠 RefusalScrubGate 先挂住再丢。
MODEL_REFUSAL_BODY = "模型拒绝回答这个问题，任务已停止。请更换模型，或调整问题后再试。"


def _usage_value(usage: Any, name: str, default: Any = None) -> Any:
    if usage is None:
        return default
    if isinstance(usage, dict):
        return usage.get(name, default)
    return getattr(usage, name, default)


def _has_no_reasoning(response: Any) -> bool:
    if str(getattr(response, "reasoning_content", None) or "").strip():
        return False
    tokens = _usage_value(getattr(response, "usage_metadata", None), "reasoning_tokens", 0)
    try:
        return int(tokens or 0) == 0
    except (TypeError, ValueError):
        return False


def _has_no_cache_hit(response: Any) -> bool:
    usage = getattr(response, "usage_metadata", None)
    cache_read = _usage_value(usage, "cache_read_tokens", None)
    if cache_read is not None:
        try:
            return int(cache_read) == 0
        except (TypeError, ValueError):
            return False
    try:
        return int(_usage_value(usage, "cache_tokens", 0) or 0) == 0
    except (TypeError, ValueError):
        return False


_NOTICE_KEY = "todo_unfinished_notice"


def _remove_previous_notices(context: Any) -> None:
    """Core 在 Rail 之后从上下文重建模型输入。只去掉本 Rail 标记的展示尾注。"""
    if context is None:
        return
    for message in context.get_messages():
        if message.role != "assistant" or not isinstance(message.content, str):
            continue
        notice = message.metadata.pop(_NOTICE_KEY, None)
        if isinstance(notice, str) and notice:
            message.content = message.content.removesuffix(notice)


def _is_resume_turn(inputs: Any) -> bool:
    """本轮请求是否在延续已有任务：交互应答（卡片 / 权限确认后的恢复）或「继续」类消息。"""
    query = getattr(inputs, "query", None)
    if isinstance(query, InteractiveInput):
        return True
    return is_resume_user_query(retrieval_text(query).strip())


def is_canned_model_refusal(response: Any) -> bool:
    """True for the short gateway stub: canned text, no reasoning, no cache hit."""
    if response is None:
        return False
    if not is_canned_refusal_text(getattr(response, "content", None)):
        return False
    if not _has_no_reasoning(response):
        return False
    return _has_no_cache_hit(response)


def bind_todo_lifecycle(tool):
    """Bind the host's session record to the SDK transaction boundary."""
    from jiuwenswarm.server.runtime.session.session_metadata import (
        check_todo_initialization,
    )

    async def guard(session_id, snapshot, *, committing=False):
        root = get_agent_sessions_dir()
        await asyncio.to_thread(check_todo_initialization, session_id, file_exists=snapshot.exists,
                                committing=committing, sessions_root=root)

    tool.snapshot_guard = guard


class FlashTodoRail(DeepAgentRail):
    """Standalone unified-todo rail (replaces ConcurrentSafeTaskPlanningRail).

    - init: build 4 Todo engines (shared TodoLockManager, never individually
      registered) and register one UnifiedTodoTool.
    - before_model_call: inject the stock todo section with tool names
      rewritten to the unified action form.
    - No outer-task-loop hooks (no after_task_iteration): TaskPlan sync /
      advance reminders are intentionally dropped.
    - Close nudge (``TodoCloseGate``): after a successful Todo mutation in this
      invoke, unfinished execution tasks get one bounded continuation prompt.
      A later text-only ending states the remaining work without changing it.

    Concurrency safety: registration goes through ``add_ability`` alone, which
    rebinds the resource-manager entry with ``refresh=True`` atomically (later
    owner wins) — no racy get-then-add against the process-global registry.
    """

    priority = 90
    inherit_to_subagents = False

    def __init__(
        self,
        disabled_tools: list[str] | set[str] | None = None,
        *,
        step_warning_rounds: int = 3,
        stale_work_tool_threshold: int = 12,
    ) -> None:
        super().__init__()
        self.system_prompt_builder = None
        self._tools: list = []
        self._disabled_tools: set[str] = set(disabled_tools or [])
        self.engines: dict = {}
        self._agent: Any = None
        self._publish_tasks = None
        self._stream_request_id = ""
        self._runtime_request_id = ""
        self._task_lock = asyncio.Lock()
        self._plan: FlashTaskPlan | None = None
        self._callback_owner = None
        self._invocation = ContextVar("flash_task_invocation", default=None)
        self._task_events_enabled = None
        self.turn_guard = None
        self._close_gate = FlashCloseGate()
        self._refusal_scrub = RefusalScrubGate()
        self._open_todos: list[tuple[str, dict[str, Any]]] = []
        self._unfinished_todos: list[tuple[str, dict[str, Any]]] = []
        self._todo_revision = -1
        self._warned_unknown_iteration = False
        # 步骤声明守卫：同一对（进行中项, 声明序号）最多连续注入几轮；连续多少次
        # 非 todo 工具调用没有 todo 更新视为陈旧。只提醒不写状态，阈值不进配置。
        self._step_warning_rounds_max = max(1, step_warning_rounds)
        self._stale_work_tool_threshold = max(1, stale_work_tool_threshold)
        self._reset_step_guard()
        self._reset_task_segments()

    def init(self, agent) -> None:
        from jiuwenswarm.agents.harness.flash.tools.execution_todo import (
            FlashCreateTool, FlashGetTool, FlashListTool, FlashModifyTool,
        )
        from openjiuwen.harness.tools.todo import TodoLockManager
        from openjiuwen.harness.workspace.workspace import WorkspaceNode

        ability_manager = getattr(agent, "ability_manager", None)
        if ability_manager is None:
            logger.warning("[FlashTodoRail] agent has no ability_manager; skip")
            return

        self._agent = agent
        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)

        if self.workspace is None:
            deep_cfg = getattr(agent, "deep_config", None) or getattr(
                agent, "_deep_config", None
            )
            workspace = getattr(deep_cfg, "workspace", None) if deep_cfg else None
            if workspace is not None:
                self.set_workspace(workspace)
        if self.workspace is None or self.sys_operation is None:
            logger.warning("[FlashTodoRail] init skip: no workspace/sys_operation")
            return

        workspace_dir = str(self.workspace.get_node_path(WorkspaceNode.TODO))
        agent_id = getattr(getattr(agent, "card", None), "id", None)
        language = (
            self.system_prompt_builder.language
            if self.system_prompt_builder
            else "cn"
        )

        shared_lock = TodoLockManager()
        engines = {
            "create": FlashCreateTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
            "list": FlashListTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
            "get": FlashGetTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
            "modify": FlashModifyTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
        }
        self.engines = engines
        # Core tools default to their existing create behavior; Flash opts in.
        engines["create"].require_explicit_plan_action = True
        for engine in engines.values():
            bind_todo_lifecycle(engine)
        unified_tool = UnifiedTodoTool(engines, language, agent_id)

        try:
            # 统一卡是 stateful（card.stateless 默认 False），add_ability 内部即
            # 以 refresh=True 在 resource_mgr 原子重绑（后注册者胜）——不在这里
            # 先 get_tool/add_tool：那对全局注册表是非原子的检查后写入，并发
            # 建同名 agent 时会竞出 "already exist"。
            ability_manager.add_ability(unified_tool.card, unified_tool)
            self._tools.append(unified_tool)
            logger.info(
                "[FlashTodoRail] unified todo tool registered "
                "(engines: create/list/get/modify, 4-in-1)"
            )
        except Exception as exc:
            logger.warning("[FlashTodoRail] register unified todo failed: %s", exc)

    def uninit(self, agent) -> None:
        try:
            if self.system_prompt_builder:
                self.system_prompt_builder.remove_section(SectionName.TODO)
            ability_manager = getattr(agent, "ability_manager", None)
            if ability_manager and self._tools:
                for tool in self._tools:
                    name = getattr(tool.card, "name", None)
                    if name:
                        try:
                            ability_manager.remove_ability(name)
                        except Exception as exc:
                            logger.debug(
                                "[FlashTodoRail] remove_ability %s failed: %s", name, exc
                            )
        except Exception as exc:
            logger.warning("[FlashTodoRail] uninit failed: %s", exc)

    def bind_task_outputs(self, publisher) -> None:
        """Called after assembly. Standalone legacy instances have no adapter binding."""
        enabled = _UNIFIED_TODO_NAME not in self._disabled_tools
        if enabled and not callable(publisher):
            raise RuntimeError("Flash Todo requires a bound task publisher")
        self._task_events_enabled = enabled
        self._publish_tasks = publisher if enabled else None

    def set_runtime_request(self, request_id) -> None:
        self._runtime_request_id = request_id or ""

    def set_streaming(self, streaming: bool, request_id: str = "") -> None:
        if not streaming and request_id and request_id != self._stream_request_id:
            return
        self._stream_request_id = request_id if streaming else ""
        self._close_gate.streaming = streaming

    def confirm_answer_drop(self, ticket: str, armed: bool) -> bool:
        return self._close_gate.consume_drop(ticket, armed)

    def stop_tasks(self, session_id: str) -> bool:
        if not self._plan or self._plan.session_id != session_id:
            return False
        self._plan.active = False
        return True

    def was_stopped(self, request_id: str) -> bool:
        return bool(self._plan and self._plan.request_id == request_id and not self._plan.active)

    def task_summary(self, request_id: str):
        plan = self._plan
        if plan is None or plan.request_id != request_id:
            return None
        return plan.summary()

    def owns_callback(self, ctx, *, bind: bool = False) -> bool:
        """Check callback ownership without exposing the current plan to the turn guard."""
        return not self._expired(ctx, bind=bind)

    def has_open_segments(self) -> bool:
        return bool(self._plan and self._plan.opened)

    def _expired(self, ctx, *, bind: bool = False) -> bool:
        if self._task_events_enabled is None:
            return False
        plan = self._plan
        if plan is None or self._callback_owner is None or not plan.owns(getattr(ctx, "session", None)):
            return True
        inherited = self._invocation.get()
        if inherited is not None:
            return inherited is not plan
        # 原生交互的控制器任务不继承外层 ContextVar。仅在前置钩子用会话中的请求事实
        # 认领本轮，回调沿用内层共享的 extra，不能按同一 session 将旧回执转给下一轮。
        extra = getattr(ctx, "extra", None)
        if not isinstance(extra, dict):
            return True
        if bind and "_flash_task_owner" not in extra:
            request = get_turn_request(ctx) or {}
            if not plan.request_id or request.get("request_id") != plan.request_id:
                return True
            extra["_flash_task_owner"] = self._callback_owner
        return extra.get("_flash_task_owner") is not self._callback_owner

    async def _recover_plan(self, session):
        items = await self._load_todo_items(session)
        return getattr(items, "snapshot", None)

    def _accept_rows(self, rows, snapshot, origin):
        self._todo_revision = snapshot.revision
        # Task numbering, step checks and displayed rows share one execution-only view.
        self._todo_rows = rows
        self._rows_loaded = True
        self._refresh_unfinished(rows)
        self._open_todos = [] if origin == "restore" else [
            (row["id"], {"content": row["content"]}) for row in rows if row["status"] == "in_progress"
        ]
        if self._consistent_open_id and not any(key == self._consistent_open_id for key, _ in self._open_todos):
            self._forget_declaration_verdict()
        if origin == "create":
            self._forget_declaration_verdict()
            self._step_warned.clear()
            self._stale_warned.clear()
            self._clear_step_warning()

    async def _accept_commit(self, plan, session, result, origin, iteration=0):
        if plan is None or plan is not self._plan or not plan.owns(session):
            return False
        state = getattr(result, "tool_commit_state", None)
        if state != "committed":
            if state == "unknown":
                plan.reliable = False
            return False
        try:
            snapshot = snapshot_from_result(result)
        except (ValueError, TypeError):
            plan.reliable = False
            logger.warning("Invalid Flash task receipt", exc_info=True)
            return False
        return await plan.accept(session, snapshot, origin=origin, iteration=iteration,
                                 on_accept=self._accept_rows, recover=lambda: self._recover_plan(session))

    async def before_invoke(self, ctx) -> None:
        reset_todo_binding()
        # HITL 交互续跑（InteractiveInput 且 raw_inputs is None）在前端属于同一条回复气泡，
        # 不重置 _created_in_invoke，防止续跑后再次 todo(action="create") 整表替换任务 ID。
        # raw_inputs 非空的首次交互与普通文本消息（含“继续”/“重新推进”）都会开启新气泡，照常重置。
        query = getattr(getattr(ctx, "inputs", None), "query", None)
        is_hitl_resume = isinstance(query, InteractiveInput) and query.raw_inputs is None
        if not is_hitl_resume:
            text = retrieval_text(query.raw_inputs if isinstance(query, InteractiveInput) else query)
            remember_turn_user_query(getattr(ctx, "session", None), text)
        if (
            "create" in self.engines
            and ctx.session is not None
            and not is_hitl_resume
        ):
            self.engines["create"].reset_invoke_marker(ctx.session.get_session_id())
        request = get_turn_request(ctx) or {}
        request_id = request.get("request_id") or self._runtime_request_id or self._stream_request_id
        continued = bool(self._plan and request_id and self._plan.request_id == request_id and self._plan.active)
        # 审批恢复可能分配新传输请求 ID。只有相同会话的活跃请求能继承文件提醒次数。
        same_session = self._plan and self._plan.owns(ctx.session)
        file_used = bool(same_session and (continued or is_hitl_resume) and self._close_gate.file_nudge_used)
        if self._plan:
            self._plan.active = False
        used = continued and self._close_gate.used
        if self._task_events_enabled is not None:
            gate = FlashCloseGate()
            gate.streaming = self._close_gate.streaming
            self._close_gate = gate
        else:
            self._close_gate.reset()
        self._close_gate.used = used
        self._close_gate.file_nudge_used = file_used
        self._hold_failed = False
        self._refusal_scrub = RefusalScrubGate()
        self._open_todos = []
        self._unfinished_todos = []
        self._todo_revision = -1
        self._reset_step_guard()
        # 任务段按请求（前端任务栈按流）计数，跨请求不沿用。
        self._reset_task_segments()
        # 只有续跑类请求（卡片作答 / 权限确认后的恢复 / 「继续」类消息）才把上一轮留下的
        # 任务当作当前工作：新问题不重开旧任务卡，也不因旧任务被催办。
        self._resume_turn = _is_resume_turn(getattr(ctx, "inputs", None))
        if self._task_events_enabled is not None:
            session = getattr(ctx, "session", None)
            if session is None:
                return
            token = get_todo_generation_token(session) if callable(getattr(session, "get_state", None)) else None
            plan = FlashTaskPlan(session.get_session_id(), request_id, token, self._publish_tasks, lock=self._task_lock)
            self._plan = plan
            self._callback_owner = object()
            binding = self._invocation.set(plan)
            if isinstance(getattr(ctx, "extra", None), dict):
                ctx.extra["_flash_task_owner_token"] = binding
            run = getattr(getattr(ctx, "inputs", None), "run_context", None)
            raw = (getattr(run, "extra", None) or {}).get("raw_query")
            pending = has_pending_step_resume(session)
            self._resume_turn = bool(self._resume_turn or continued or request.get("is_supplement")
                                     or pending or (isinstance(raw, str) and is_resume_user_query(raw)))
            if self._resume_turn and self._task_events_enabled:
                self._rows_loaded = True
                snapshot = await self._recover_plan(session)
                if snapshot is None:
                    plan.reliable = False
                elif pending or any(row.get("status") in ("pending", "in_progress")
                                    and not is_persistent_todo(row) for row in snapshot.todos):
                    await plan.accept(session, snapshot, origin="restore", on_accept=self._accept_rows,
                                      recover=lambda: self._recover_plan(session))
            return
        if self._resume_turn and getattr(ctx, "session", None) is not None:
            # 续跑请求一开始就读取未完成清单：模型首轮直接用文字收尾时也要能催办，
            # 不能等到首个工作工具或步骤声明之后。
            await self._ensure_rows_loaded(ctx.session)

    async def after_invoke(self, ctx) -> None:
        try:
            # A failed or paused execution may have no final model answer.
            if self._task_events_enabled and self._plan and self._invocation.get() is self._plan:
                await self._plan.close_segments(getattr(ctx, "session", None))
        finally:
            extra = getattr(ctx, "extra", None)
            binding = extra.pop("_flash_task_owner_token", None) if isinstance(extra, dict) else None
            if binding is not None:
                if self._invocation.get() is self._plan:
                    self._callback_owner = None
                self._invocation.reset(binding)

    async def before_model_call(self, ctx) -> None:
        if self._expired(ctx, bind=True):
            return
        if getattr(getattr(ctx, "inputs", None), "react_iteration", None) == 1:
            _remove_previous_notices(getattr(ctx, "context", None))
        # 每轮从 ctx.agent 现取活 builder（评审 D3）：热重载重建 builder 时用旧实例会把
        # todo@430 写进旧 builder。
        builder = getattr(getattr(ctx, "agent", None), "system_prompt_builder", None) or self.system_prompt_builder
        if builder is not None:
            self.system_prompt_builder = builder
        self._inject_todo_section()
        if self._waiting_or_stopped(ctx):
            return
        if self._in_rollback(ctx):
            # 回退后的正文是向用户的说明,不是任务结果:先在正文发出前关闭本轮打开的
            # 任务段,并跳过待办收尾提醒,说明正文原样送达。
            if self._task_events_enabled and self._plan is not None:
                await self._plan.close_segments(ctx.session)
            else:
                await self._close_lazy_task_segments(ctx.session)
        self._inject_step_warning()
        if self.turn_guard is None:
            await self.arm_close(ctx)

    @staticmethod
    def _in_rollback(ctx) -> bool:
        extra = getattr(ctx, "extra", None)
        return isinstance(extra, dict) and ROLLBACK_COUNT_EXTRA_KEY in extra

    async def arm_close(self, ctx, *, hold_reply=False):
        if self._in_rollback(ctx):
            hold_reply = False
        can_nudge = self._can_nudge(ctx)
        await self._close_gate.arm(ctx.session, can_nudge=can_nudge)
        self._hold_failed = bool(self._task_events_enabled and can_nudge and not self._close_gate.used
                                 and not self._close_gate.can_replace_text)
        # 待办 hold 会吞掉整段正文。它没挂上时（不能催办，或催办已经用过），
        # 只挂住仍可能是拒答的短前缀，避免原文和停止提示拼在一起。
        if hold_reply and (not can_nudge or self._close_gate.used):
            await self._close_gate.hold_reply(ctx.session)
        if not self._close_gate.held and (not can_nudge or self._close_gate.used):
            await self._refusal_scrub.arm(ctx.session)

    async def after_model_call(self, ctx) -> None:
        if self._expired(ctx):
            return
        prepare_todo_batch(ctx)
        if self.turn_guard is None:
            await self.finish_close(ctx)

    async def finish_close(self, ctx, guard=None):
        gate = self._close_gate
        scrub = self._refusal_scrub
        if guard is None:
            gate.join_delivery_hold(ctx)
        if self._in_rollback(ctx):
            # 回退收尾说明不替换正文、不追加未完成待办后缀:放行已暂存的正文。
            await gate.finish(ctx.session, dropped=False)
            await scrub.finish(ctx.session, dropped=False)
            return
        if self._waiting_or_stopped(ctx):
            await gate.finish(ctx.session, dropped=False)
            await scrub.finish(ctx.session, dropped=False)
            return
        if self._replace_canned_refusal(ctx):
            # 先丢掉挂起的拒答原文，再写提示。顺序反了会被同一次 hold 一起丢掉。
            await gate.finish(ctx.session, dropped=True)
            coordinator = round_hold_coordinator(ctx) if guard is None else None
            if coordinator is not None and coordinator.pending:
                # 强制收尾后不能等后续钩子。先丢弃交付侧仍扣住的拒答，
                # 否则 task.complete 会提前冲出原文，替换提示也会被缓冲。
                coordinator.declare("todo", "drop")
                await coordinator.commit(ctx.session)
            await scrub.finish(ctx.session, dropped=True)
            # 进行中的待办会把后续正文收进任务卡。先收口，停止提示才落在回答气泡。
            await self._close_open_task_segment(ctx.session)
            await self._emit_refusal_body(ctx.session)
            return
        if getattr(self, "_hold_failed", False) and guard is None:
            await gate.finish(ctx.session, dropped=False)
            return
        response = getattr(ctx.inputs, "response", None)
        dropped = False
        try:
            if self._expired(ctx) or self._waiting_or_stopped(ctx):
                return
            if self._task_events_enabled is None:
                dropped = gate.attach(response, can_nudge=self._can_nudge(ctx))
            else:
                can_nudge = self._can_nudge(ctx)
                dropped = await gate.commit_nudge(ctx.session, response, can_nudge)
                if gate.drop_failed and guard is None:
                    return
            if not dropped and guard is not None:
                dropped = await guard.check_delivery(ctx, gate)
                if self._expired(ctx):
                    return
                if not dropped and guard.final_answer(ctx):
                    await self._plan.close_segments(ctx.session)
            elif dropped:
                logger.info(
                    "[FlashTodoRail] todo close nudge: unfinished=%s",
                    [todo_id for todo_id, _ in self._unfinished_todos],
                )
        finally:
            await gate.finish(ctx.session, dropped=dropped)
            await scrub.finish(ctx.session, dropped=False)
        if not dropped and ctx.session is not None and self._task_events_enabled is not False:
            await self._track_step_declaration(ctx)
        response = getattr(ctx.inputs, "response", None)
        if dropped or ctx.session is None:
            return
        if int(getattr(ctx.inputs, "react_iteration", 0) or 0) <= 0 or not self._unfinished_todos:
            return
        if response is None or getattr(response, "tool_calls", None):
            return
        if (getattr(response, "finish_reason", None) == "length"
                or not isinstance(getattr(response, "content", None), str) or not response.content.strip()):
            return
        remaining = ", ".join(f"{todo_id} ({meta['status']})" for todo_id, meta in self._unfinished_todos)
        suffix = f"\n\n本轮仍未完成的待办：{remaining}。这些待办尚未确认完成，本轮执行已结束。"
        if isinstance(getattr(response, "metadata", None), dict):
            response.metadata[_NOTICE_KEY] = suffix
        if response.content.endswith(suffix):
            return
        await self.append_answer_suffix(ctx, suffix)

    async def append_answer_suffix(self, ctx, suffix: str) -> None:
        """Keep the saved answer and its streamed text in sync."""
        ctx.inputs.response.content += suffix
        await self._write_control(ctx.session, "llm_output", {"content": suffix, "result_type": "answer"})

    async def before_tool_call(self, ctx) -> None:
        expired = self._expired(ctx, bind=True)
        if isinstance(ctx.inputs, ToolCallInputs) and FlashCloseGate.is_file_nudge(ctx.inputs.tool_call):
            # 失效或重复回调也不能执行真实 todo，更不能读取另一请求的提示。
            mark_skipped(ctx)
            prompt = None if expired else self._close_gate.take_file_nudge(ctx.inputs.tool_call)
            if prompt:
                ctx.inputs.tool_result = prompt
                ctx.inputs.tool_msg = ToolMessage(content=prompt, tool_call_id=ctx.inputs.tool_call.id)
            return
        if expired or self._task_events_enabled is False:
            return
        bind_todo_batch(ctx, self.engines.get("modify"))
        if not isinstance(ctx.inputs, ToolCallInputs) or not is_todo_close_nudge(ctx.inputs.tool_call):
            return
        nudge_id = self._close_gate.nudge_id
        if self._task_events_enabled and (not nudge_id or nudge_id != ctx.inputs.tool_call.id):
            return
        remaining = "\n".join(
            f"- id={todo_id} status={meta['status']} content={meta.get('content', '')}"
            for todo_id, meta in self._unfinished_todos
        )
        msg = (
            "[TODO_CLOSE_REQUIRED] 本轮仍有未完成的工作。能继续时请实际调用工具执行，"
            "真实完成后再用 todo(action=\"modify\") 更新状态；不要只更新状态来冒充完成。"
            "如果需要用户补充信息、确认或确实无法继续，请明确说明阻塞及未完成内容，保留真实状态。"
            "这次只提醒一次。上一轮正文未送达用户，下一轮应完整回复，不能引用它。\n"
            + remaining
        )
        self._close_gate.nudge_id = None
        mark_skipped(ctx)
        ctx.inputs.tool_result = msg
        ctx.inputs.tool_msg = ToolMessage(
            content=msg, tool_call_id=str(getattr(ctx.inputs.tool_call, "id", "") or "")
        )

    async def after_tool_call(self, ctx) -> None:
        if self._expired(ctx) or self._task_events_enabled is False:
            return
        if self._task_events_enabled and isinstance(ctx.inputs, ToolCallInputs):
            error = getattr(ctx, "exception", None)
            if error is not None or was_skipped(ctx):
                if getattr(error, "tool_commit_state", None) == "unknown":
                    self._plan.reliable = False
                return
            if ctx.inputs.tool_name != _UNIFIED_TODO_NAME:
                if not self._waiting_or_stopped(ctx) and ctx.inputs.tool_result is not None:
                    await self._plan.work(ctx.session, getattr(ctx.inputs, "react_iteration", 0))
                    if not self._expired(ctx):
                        self._track_work_tool()
                return
            action = _todo_action(ctx.inputs.tool_args)
            if action in ("create", "modify") and not is_todo_close_nudge(ctx.inputs.tool_call):
                if await self._accept_commit(self._plan, ctx.session, ctx.inputs.tool_result, action,
                                             getattr(ctx.inputs, "react_iteration", 0)):
                    self._work_tool_streak = 0
            return
        if not isinstance(ctx.inputs, ToolCallInputs) or ctx.inputs.tool_name != _UNIFIED_TODO_NAME:
            if isinstance(ctx.inputs, ToolCallInputs):
                # 首个工作工具补发任务段 start（create 轮自动置进行中的首项、续跑会话都走这里）。
                self._work_tool_seen = True
                await self._lazy_start_open_tasks(ctx)
                self._track_work_tool()
            return
        # 模型碰了 todo（含失败的调用）：陈旧计数从零开始。
        self._work_tool_streak = 0
        if is_todo_close_nudge(ctx.inputs.tool_call):
            return
        if _todo_action(ctx.inputs.tool_args) not in ("create", "modify"):
            return
        result = ctx.inputs.tool_result
        if getattr(ctx, "exception", None) is not None or result is None:
            return
        success = result.get("success") if isinstance(result, dict) else getattr(result, "success", None)
        if success is False:
            return
        snapshot = snapshot_from_result(ctx.inputs.tool_result)
        if snapshot is not None:
            if snapshot.revision < self._todo_revision:
                return
            self._todo_revision = snapshot.revision
            rows = snapshot.todos
        else:
            items = await self._load_todo_items(ctx.session)
            if items is None:
                return
            rows = [{"id": item.id, "content": item.content,
                     "status": getattr(item.status, "value", item.status),
                     "meta_data": getattr(item, "meta_data", None)} for item in items]
        prev_rows = list(self._todo_rows) if self._rows_loaded else None
        is_create = _todo_action(ctx.inputs.tool_args) == "create"
        await self._apply_rows(ctx.session, rows, prev_rows, defer_start=is_create)
        if is_create and self._work_tool_seen:
            # create 与首个工作工具同批调用，工作工具可能先结束：那时列表还没加载，懒启动
            # 无事可做。工作已经发生，这里立即补发 start，不必等下一个工作工具。
            await self._lazy_start_open_tasks(ctx)

    async def _apply_rows(
        self,
        session: Any,
        rows: list[dict[str, Any]],
        prev_rows: list[dict[str, Any]] | None,
        *,
        defer_start: bool = False,
    ) -> None:
        """用一份新快照刷新跟踪状态并映射任务段事件（todo 工具回执与守卫自动纠正共用）。"""
        self._todo_rows = rows
        self._rows_loaded = True
        await self._emit_task_transitions(session, rows, prev_rows, defer_start=defer_start)
        self._open_todos = [(row["id"], {"content": row.get("content", "")})
                            for row in rows if row.get("status") == "in_progress"]
        self._refresh_unfinished(rows)
        if self._consistent_open_id and all(
            todo_id != self._consistent_open_id for todo_id, _ in self._open_todos
        ):
            # 进行中的任务换了：上一任务的「声明一致」说明不了当前任务的状态。
            self._forget_declaration_verdict()

    # ── 步骤声明守卫（S_05 N22）：检测 + 自动纠正，失败退回提醒 ──────────────
    def _reset_step_guard(self) -> None:
        self._todo_rows: list[dict[str, Any]] = []
        self._rows_loaded = False
        self._pending_step_warning: str | None = None
        self._pending_warning_key: tuple[str, Any] | None = None
        self._step_warning_rounds = 0
        self._step_warned: set[tuple[str, int]] = set()
        # 「最近一次声明与任务卡一致」只对该次声明对应的任务有效；换任务或本轮没有
        # 声明即失效，否则旧的 True 会一直挡住陈旧兜底。
        self._last_declaration_consistent: bool | None = None
        self._consistent_open_id: str | None = None
        self._work_tool_streak = 0
        self._stale_warned: set[str] = set()
        self._resume_turn = False

    # ── 任务段事件（S_05 N23）：task.start / task.complete / task.update ──────
    # relay-claw 把正文归进任务卡要两个条件同时成立：task.start 打开任务段，且
    # task.update 快照里有进行中项（否则它会剥掉正文上的任务上下文）。这里只把
    # 任务状态映射成事件，不改写任务文件；TaskPlan 同步与推进提醒仍不启用。
    def _reset_task_segments(self) -> None:
        self._task_started: set[str] = set()
        self._task_started_at: dict[str, float] = {}
        self._task_closed: set[str] = set()
        # 本请求是否已向前端发过任务快照（todo 回执、自动切换或续跑懒启动任一处）。
        self._task_update_emitted = False
        # 本请求是否已有工作工具结束：决定 create 回调要不要立即打开首个任务段。
        self._work_tool_seen = False

    async def _ensure_rows_loaded(self, session: Any) -> bool:
        """本 invoke 首次需要任务列表时读一次；没有列表或读取失败返回 False。"""
        if not self._todo_rows and not self._rows_loaded:
            if not self._resume_turn:
                # 新一轮请求不主动读取上一轮留下的任务列表：旧任务不重开任务段、不催办，
                # 也不参与步骤声明比对；模型在本轮调用 todo 工具后再按回执处理。
                return False
            self._rows_loaded = True
            items = await self._load_todo_items(session)
            if items is None:
                return False
            self._todo_rows = [
                {"id": item.id, "content": item.content,
                 "status": str(getattr(item.status, "value", item.status) or ""),
                 "meta_data": getattr(item, "meta_data", None)}
                for item in items
            ]
            # 续跑：磁盘上已有的未完成项同样进入收尾催办，不要求本请求先碰过 todo 工具。
            self._refresh_unfinished(self._todo_rows)
        return bool(self._todo_rows)

    def _refresh_unfinished(self, rows: list[dict[str, Any]]) -> None:
        """未完成的普通任务：收尾催办与「本轮仍未完成的待办」后缀都以它为准。"""
        self._unfinished_todos = [
            (row["id"], {"content": row.get("content", ""), "status": row["status"]})
            for row in rows if row.get("status") in ("pending", "in_progress") and not is_persistent_todo(row)
        ]

    async def _lazy_start_open_tasks(self, ctx) -> None:
        """工作工具调用后，为本 invoke 还没打开的进行中项补发 task.start。

        create 轮工具自动置进行中的首项不在这里之外的任何地方立即发 start：
        「只建待办 + 回复用户」时正文必须留在主气泡（与 deep 的懒启动一致）。
        """
        session = ctx.session
        if session is None:
            return
        await self._ensure_rows_loaded(session)
        rows = self._todo_rows
        for index, row in enumerate(rows):
            if self._segment_needs_start(row):
                await self._emit_task_start(session, row, index, len(rows))
        if not self._task_update_emitted and rows:
            # 本请求还没发过任务快照（续跑时列表可能已被步骤声明检查加载）：
            # 正文归属还要求快照里有进行中项，这里补发同一份。
            await self._emit_task_update(session, rows)

    def _segment_needs_start(self, row: dict[str, Any]) -> bool:
        """进行中的普通任务，且这一段在本请求里还没打开（已收口后被改回进行中除外）。"""
        todo_id = str(row.get("id", ""))
        if _row_status(row) != "in_progress" or is_persistent_todo(row):
            return False
        return todo_id not in self._task_started or todo_id in self._task_closed

    async def _start_if_newly_in_progress(
        self,
        session: Any,
        row: dict[str, Any],
        index: int,
        total: int,
        prev: list[dict[str, Any]] | None,
        was: str | None,
    ) -> None:
        """只在快照里「看到它从未进行中变成进行中」时发 start。

        本 invoke 首份快照里已在进行中的项没有前一状态可比，交给工作工具后的
        懒启动，避免建完待办就把正文吞进任务段。
        """
        if prev is None or was == "in_progress":
            return
        if self._segment_needs_start(row):
            await self._emit_task_start(session, row, index, total)

    async def _emit_task_transitions(
        self,
        session: Any,
        rows: list[dict[str, Any]],
        prev: list[dict[str, Any]] | None,
        *,
        defer_start: bool,
    ) -> None:
        """按前后两份快照映射状态转换；prev 为 None 表示本 invoke 此前没有快照。"""
        if session is None:
            return
        total = len(rows)
        prev_status = {str(r.get("id", "")): _row_status(r) for r in prev or []}
        seen: set[str] = set()
        # 先关后开：已结束项的 complete 全部先于新进行中项的 start，与它们在列表里的
        # 先后无关，前端任务栈才能按约定换段。
        for index, row in enumerate(rows):
            if not self._is_tracked_task(row):
                continue
            todo_id = str(row.get("id", ""))
            seen.add(todo_id)
            status = _row_status(row)
            was = prev_status.get(todo_id)
            if status in ("completed", "cancelled"):
                await self._close_task(session, row, index, total, was, status)
            elif status == "pending" and was == "in_progress":
                # 已开始的任务退回待办（如自动切换时让位）：关闭它的任务段，但不记作完成。
                await self._emit_task_complete(session, row, "skipped")
        # 被删除的进行中项不在新快照里，已打开的任务段同样要收口。
        for row in prev or []:
            todo_id = str(row.get("id", ""))
            if todo_id in self._task_started and todo_id not in seen and todo_id not in self._task_closed:
                await self._emit_task_complete(session, row, "skipped")
        if not defer_start:
            for index, row in enumerate(rows):
                if _row_status(row) == "in_progress" and self._is_tracked_task(row):
                    await self._start_if_newly_in_progress(
                        session, row, index, total, prev, prev_status.get(str(row.get("id", ""))),
                    )
        await self._emit_task_update(session, rows)

    @staticmethod
    def _is_tracked_task(row: dict[str, Any]) -> bool:
        """参与任务段与守卫判定的只有带 id 的普通任务，持久提醒项不算。"""
        return bool(str(row.get("id", ""))) and not is_persistent_todo(row)

    async def _close_task(
        self,
        session: Any,
        row: dict[str, Any],
        index: int,
        total: int,
        prev_status: str | None,
        status: str,
    ) -> None:
        todo_id = str(row.get("id", ""))
        if todo_id in self._task_closed:
            # 已收口的项在后续快照里仍是已结束状态，不重复发 complete（时长也会算错）。
            return
        if todo_id not in self._task_started:
            if prev_status == "pending":
                # 待办直接结束：先补 start 再 complete，否则前端看不到这一段。
                await self._emit_task_start(session, row, index, total)
            elif prev_status != "in_progress":
                # 本次请求开始前就已结束的项，没有需要关闭的任务段。
                return
        await self._emit_task_complete(
            session, row, "succeeded" if status == "completed" else "skipped",
        )

    async def _emit_task_start(
        self, session: Any, row: dict[str, Any], index: int, total: int,
    ) -> None:
        todo_id = str(row.get("id", ""))
        content = str(row.get("content", "") or "")
        self._task_started.add(todo_id)
        self._task_closed.discard(todo_id)
        # 重新打开（完成后又置回进行中）按新的一段计时。
        started_at = time.time()
        self._task_started_at[todo_id] = started_at
        logger.info("[FlashTodoRail] task.start: todo:%s - %s", todo_id, content)
        await self._write_control(session, "task.start", {
            "task_id": f"todo:{todo_id}",
            "task_content": content,
            "task_index": index,
            "total_tasks": total,
            "timestamp": started_at,
            "source": "todo",
        })

    async def _emit_task_complete(
        self, session: Any, row: dict[str, Any], status: str,
    ) -> None:
        todo_id = str(row.get("id", ""))
        content = str(row.get("content", "") or "")
        started_at = self._task_started_at.get(todo_id)
        duration_ms = int((time.time() - started_at) * 1000) if started_at else 0
        self._task_closed.add(todo_id)
        logger.info(
            "[FlashTodoRail] task.complete: todo:%s - %s (%dms)", todo_id, status, duration_ms,
        )
        await self._write_control(session, "task.complete", {
            "task_id": f"todo:{todo_id}",
            "task_content": content,
            "status": status,
            "duration_ms": duration_ms,
            "error": None,
            "timestamp": time.time(),
            "source": "todo",
        })

    async def _emit_task_update(self, session: Any, rows: list[dict[str, Any]]) -> None:
        """全量任务快照；前端据此判定「有进行中任务」，正文才会归进任务段。"""
        tasks: list[dict[str, Any]] = []
        counts = {"completed": 0, "in_progress": 0, "pending": 0}
        for index, row in enumerate(rows):
            if is_persistent_todo(row):
                continue
            status = _row_status(row)
            counts[status] = counts.get(status, 0) + 1
            tasks.append({
                "task_id": f"todo:{row.get('id', '')}",
                "task_content": str(row.get("content", "") or ""),
                "task_index": index,
                "source": "todo",
                "status": status,
            })
        await self._write_control(session, "task.update", {
            "tasks": tasks,
            "total_tasks": len(tasks),
            "completed_tasks": counts["completed"],
            "in_progress_tasks": counts["in_progress"],
            "pending_tasks": counts["pending"],
            "timestamp": time.time(),
            "source": "todo",
        })
        self._task_update_emitted = True

    def _guard_language(self) -> str:
        language = getattr(self.system_prompt_builder, "language", None) or "cn"
        return "cn" if language in ("cn", "zh") else "en"

    def _remember_declaration_verdict(self, open_id: str) -> None:
        """记下一次「声明与任务卡一致」：只对这次对应的任务有效，并视为一次进展。"""
        self._last_declaration_consistent = True
        self._consistent_open_id = open_id
        self._work_tool_streak = 0

    def _forget_declaration_verdict(self) -> None:
        self._last_declaration_consistent = None
        self._consistent_open_id = None

    async def _track_step_declaration(self, ctx) -> None:
        """把本轮回复里的步骤声明与任务卡进行中项比对，不一致时挂起纠偏提醒。"""
        response = getattr(ctx.inputs, "response", None)
        parsed = parse_step_declaration(
            getattr(response, "content", None), self._guard_language(),
        )
        if parsed is None:
            # 本轮没有步骤声明：无法判定，之前的「一致」不能继续沿用。
            self._forget_declaration_verdict()
            return
        index, declared_name = parsed
        if index is None:
            # 未带序号同样无法判定；陈旧兜底按「声明未对应到进行中项」处理。
            self._forget_declaration_verdict()
            return
        # 续跑场景：本 invoke 还没碰过 todo，先读一次列表再比对。
        if not await self._ensure_rows_loaded(ctx.session):
            return
        if not self._todo_rows:
            return
        verdict = resolve_step_declaration(
            self._todo_rows, index, self._guard_language(), declared_name,
        )
        if verdict.warning is None:
            if verdict.consistent:
                self._remember_declaration_verdict(verdict.open_key)
                self._clear_step_warning()
            return
        self._last_declaration_consistent = False
        target = self._todo_row_at(verdict.target_index)
        previous = [
            row for row in self._todo_rows
            if _row_status(row) == "in_progress" and not is_persistent_todo(row)
        ]
        if (self._can_auto_advance(target)
                and await self._auto_advance_declaration(ctx.session, verdict.target_index)):
            # 模型已声明在做这一项：状态与任务段同步切过去，后续正文归进正确的任务卡。
            self._remember_declaration_verdict(str(target.get("id", "")))
            self._clear_step_warning()
            self._arm_advance_notice(verdict.target_index, target, previous)
            return
        # 去重与注入前复核都按解析后的任务身份：名称把序号纠正到别处后，再按原始序号复核
        # 会把别的任务当成声明目标，误判为「已经一致」而丢掉提醒。
        key = (verdict.open_key, verdict.target_index or index)
        if key in self._step_warned:
            return
        self._step_warned.add(key)
        self._pending_step_warning = verdict.warning
        self._pending_warning_key = key
        self._step_warning_rounds = 0
        logger.info(
            "[FlashTodoRail] step guard mismatch: open=%s declared_index=%s target_index=%s",
            verdict.open_key or "<none>",
            index,
            verdict.target_index,
        )

    def _todo_row_at(self, index: int | None) -> dict[str, Any] | None:
        if index is None or not 1 <= index <= len(self._todo_rows):
            return None
        return self._todo_rows[index - 1]

    @staticmethod
    def _can_auto_advance(row: dict[str, Any] | None) -> bool:
        """只有普通待办项能由声明切换。

        持久提醒不是执行步骤：把它置为进行中，修改引擎还会顺手清掉它的保护标记。
        """
        return row is not None and _row_status(row) == "pending" and not is_persistent_todo(row)

    async def _auto_advance_declaration(self, session: Any, index: int) -> bool:
        """按模型的步骤声明落实切换：原进行中项退回 pending、第 index 项置 in_progress。

        「开始另一项」不等于「上一项已完成」：退回待办保留它的未完成状态，是否完成
        仍由模型明确操作。只落实模型已经声明的切换，不按顺序推进。修改引擎缺失、
        调用异常或回执里没有可用快照时返回 False，由调用方退回「只提醒」；已结束
        的声明项不走这里。
        """
        modify = self.engines.get("modify")
        if modify is None or session is None:
            return False
        if not self._auto_advance_allowed(index):
            return False
        prev_rows = list(self._todo_rows)
        updates = [
            {"id": str(row.get("id", "")), "status": "pending"}
            for row in prev_rows
            if _row_status(row) == "in_progress" and not is_persistent_todo(row)
        ]
        updates.append({"id": str(prev_rows[index - 1].get("id", "")), "status": "in_progress"})
        plan = self._plan
        try:
            result = await modify.invoke({"action": "update", "todos": updates}, session=session)
        except Exception as exc:
            logger.warning("[FlashTodoRail] step guard auto-advance failed: %s", exc)
            return False
        if self._task_events_enabled:
            return await self._accept_commit(plan, session, result, "step")
        snapshot = snapshot_from_result(result)
        if snapshot is None or snapshot.revision < self._todo_revision:
            logger.info("[FlashTodoRail] step guard auto-advance skipped: no committed snapshot")
            return False
        self._todo_revision = snapshot.revision
        logger.info("[FlashTodoRail] step guard auto-advance: -> item %s", index)
        await self._apply_rows(session, snapshot.todos, prev_rows)
        await self._publish_todo_updated(session, result)
        return True

    def _auto_advance_allowed(self, index: int) -> bool:
        """统一 todo 工具可用，且声明序号能对上当前任务列表。"""
        if _UNIFIED_TODO_NAME in self._disabled_tools:
            return False
        return 1 <= index <= len(self._todo_rows)

    def _track_work_tool(self) -> None:
        """进行中项连续多次工作工具调用没有 todo 更新，且声明无法对应到它 → 陈旧提醒。"""
        self._work_tool_streak += 1
        if self._pending_step_warning is not None or self._last_declaration_consistent:
            return
        if self._work_tool_streak < self._stale_work_tool_threshold:
            return
        for todo_id, meta in self._open_work_items():
            if todo_id in self._stale_warned:
                continue
            self._stale_warned.add(todo_id)
            self._pending_step_warning = _step_warning_text(
                self._guard_language(),
                "stale",
                open=str(meta.get("content", "") or ""),
                streak=self._work_tool_streak,
            )
            self._pending_warning_key = (_STALE_WARNING_KEY, todo_id)
            logger.info(
                "[FlashTodoRail] step guard stale: task_id=%s streak=%s",
                todo_id,
                self._work_tool_streak,
            )
            return

    def _clear_step_warning(self) -> None:
        self._pending_step_warning = None
        self._pending_warning_key = None
        self._step_warning_rounds = 0

    def _open_work_items(self) -> list[tuple[str, dict[str, Any]]]:
        """最新快照里进行中的普通任务，供陈旧提醒使用（持久提醒项不是执行步骤）。

        `_open_todos` 保持原样：它只记录经 todo 回执确认的进行中项，拒答时取消的仍是这一批，
        不因续跑懒加载而扩大；收尾催办看的未完成清单在懒加载后另行刷新（`_refresh_unfinished`）。
        """
        return [
            (str(row.get("id", "")), {"content": str(row.get("content", "") or "")})
            for row in self._todo_rows
            if _row_status(row) == "in_progress" and not is_persistent_todo(row)
        ]

    def _arm_advance_notice(
        self,
        index: int,
        declared: dict[str, Any],
        previous: list[dict[str, Any]],
    ) -> None:
        """自动切换后提醒一次：上一项只是退回待办，是否完成仍由模型判定。"""
        if not previous:
            return
        separator = "、" if self._guard_language() == "cn" else ", "
        names = separator.join(str(row.get("content", "") or "") for row in previous)
        self._pending_step_warning = _step_warning_text(
            self._guard_language(), "advance",
            index=index, declared=str(declared.get("content", "") or ""), previous=names,
        )
        self._pending_warning_key = (
            _ADVANCE_NOTICE_KEY, tuple(str(row.get("id", "")) for row in previous),
        )

    def _warning_still_valid(self, key: tuple[str, Any]) -> bool:
        """注入前按最新任务卡复核：上一轮工具调用可能已经把状态改对了。"""
        if key[0] == _STALE_WARNING_KEY:
            return key[1] in {todo_id for todo_id, _ in self._open_work_items()}
        if key[0] == _ADVANCE_NOTICE_KEY:
            # 上一项已不再是待办（模型已标完成或取消）时，这条提醒没有必要再注入。
            pending_ids = {
                str(row.get("id", "")) for row in self._todo_rows if _row_status(row) == "pending"
            }
            return any(todo_id in pending_ids for todo_id in key[1])
        if not self._todo_rows:
            return True
        return not resolve_step_declaration(
            self._todo_rows, int(key[1]), self._guard_language(),
        ).consistent

    def _inject_step_warning(self) -> None:
        """把纠偏提醒追加到 430 todo 段末尾；430 段每轮由本 rail 重渲染，提醒随轮次消失。"""
        builder = self.system_prompt_builder
        if self._pending_step_warning is None or builder is None or not self._tools:
            return
        if _UNIFIED_TODO_NAME in self._disabled_tools:
            return
        key = self._pending_warning_key
        if key is None or not self._warning_still_valid(key):
            self._clear_step_warning()
            return
        section = builder.get_section(SectionName.TODO)
        if section is None or not isinstance(section.content, dict):
            return
        content = {
            lang: f"{text}\n\n{self._pending_step_warning}"
            for lang, text in section.content.items()
        }
        builder.add_section(PromptSection(
            name=section.name,
            content=content,
            priority=section.priority,
            category=getattr(section, "category", None),
        ))
        if key[0] in (_STALE_WARNING_KEY, _ADVANCE_NOTICE_KEY):
            self._clear_step_warning()
            return
        self._step_warning_rounds += 1
        if self._step_warning_rounds >= self._step_warning_rounds_max:
            self._clear_step_warning()

    def _replace_canned_refusal(self, ctx) -> bool:
        response = getattr(ctx.inputs, "response", None)
        if response is None:
            return False
        if getattr(response, "tool_calls", None):
            return False
        if not is_canned_model_refusal(response):
            return False
        response.content = MODEL_REFUSAL_BODY
        response.tool_calls = []
        ctx.request_force_finish({
            "output": MODEL_REFUSAL_BODY,
            "result_type": "answer",
        })
        logger.info("[FlashTodoRail] canned model refusal; writing the notice into the answer body")
        return True

    async def _close_open_task_segment(self, session: Any) -> None:
        if session is None:
            return
        if self._task_events_enabled:
            if not self._open_todos:
                await self._plan.close_segments(session)
            else:
                plan = self._plan
                result = await self._persist_cancel_open_todos(session, list(self._open_todos))
                if result is not None:
                    await self._accept_commit(plan, session, result, "refusal")
            return
        if not self._open_todos:
            # 续跑会话的任务段由懒启动打开，没有经 todo 回执确认的进行中项可取消：只关
            # 闭任务段、不改写任务文件，停止提示才不会被收进任务卡。
            await self._close_lazy_task_segments(session)
            return
        open_todos = list(self._open_todos)
        result = await self._persist_cancel_open_todos(session, open_todos)
        if result is None:
            return
        self._open_todos = []
        await self._publish_todo_updated(session, result)
        for todo_id, meta in open_todos:
            self._task_closed.add(todo_id)
            await self._write_control(session, "task.complete", {
                "task_id": f"todo:{todo_id}",
                "task_content": str(meta.get("content") or ""),
                "status": "skipped",
                "duration_ms": 0,
                "source": "todo",
            })

    async def _close_lazy_task_segments(self, session: Any) -> None:
        """关闭懒启动打开、本请求尚未收口的任务段（只发事件，不改任务状态）。"""
        for row in self._todo_rows:
            todo_id = str(row.get("id", ""))
            if todo_id in self._task_started and todo_id not in self._task_closed:
                await self._emit_task_complete(session, row, "skipped")

    async def close_started_tasks_as_skipped(self, session: Any) -> None:
        if self._task_events_enabled and self._plan is not None:
            await self._plan.close_segments(session)
        else:
            await self._close_lazy_task_segments(session)

    async def _publish_todo_updated(self, session: Any, result: Any) -> None:
        """用修改引擎回执里的已提交快照补发 todo.updated。

        不经工具调用流程的写入（拒答取消、守卫自动切换）不会触发流式 rail 的
        todo.updated，而部分前端渠道的任务列表只认这个事件。
        """
        rows = await self._refusal_todo_rows(session, result)
        if rows is None:
            return
        payload = {"todos": rows}
        meta = getattr(rows, "todo_meta", None)
        if meta is not None:
            payload["todo_meta"] = meta
        await self._write_control(session, "todo.updated", payload)

    async def _persist_cancel_open_todos(self, session: Any, open_todos: list) -> dict[str, Any] | None:
        modify = self.engines.get("modify")
        ids = [todo_id for todo_id, _ in open_todos]
        if modify is None or not ids:
            logger.warning("[FlashTodoRail] refusal cancel skipped: no modify engine")
            return None
        try:
            result = await modify.invoke({"action": "cancel", "ids": ids}, session=session)
        except Exception as exc:
            logger.warning("[FlashTodoRail] refusal cancel failed: %s", exc)
            return None
        if self._task_events_enabled:
            return result
        message = str(result.get("message") or "") if isinstance(result, dict) else ""
        if not message.startswith("Successfully cancelled"):
            logger.warning("[FlashTodoRail] refusal cancel rejected: %s", message)
            return None
        return result

    async def _refusal_todo_rows(self, session: Any, result: dict[str, Any]) -> list[dict[str, Any]] | None:
        """优先使用取消回执；旧引擎沿用读取路径。"""
        snapshot = snapshot_from_result(result)
        # 回执内容与版本必须配对，避免混入后续提交。
        items = snapshot.todos if snapshot is not None else await self._load_todo_items(session)
        if items is None:
            return None
        if not versioned_todo_output():
            return format_todos_for_frontend(items)
        if snapshot is None:
            snapshot = getattr(items, "snapshot", None)
        if snapshot is None or not snapshot.exists or not snapshot.read_authoritative:
            return None
        return project_todo_snapshot(snapshot)

    async def _load_todo_items(self, session: Any) -> list[Any] | None:
        list_engine = self.engines.get("list")
        if list_engine is None:
            return None
        try:
            return await list_engine.load_todos(session.get_session_id())
        except Exception as exc:
            logger.debug("[FlashTodoRail] load todos for refusal close failed: %s", exc)
            return None

    @staticmethod
    async def _write_control(session: Any, stream_type: str, payload: dict[str, Any]) -> None:
        try:
            await session.write_stream(OutputSchema(type=stream_type, index=0, payload=payload))
        except Exception as exc:
            logger.warning("[FlashTodoRail] %s failed: %s", stream_type, exc)

    @staticmethod
    async def _emit_refusal_body(session: Any) -> None:
        if session is None:
            return
        try:
            await session.write_stream(OutputSchema(
                type="llm_output",
                index=0,
                payload={"content": MODEL_REFUSAL_BODY, "result_type": "answer"},
            ))
        except Exception as exc:
            logger.warning("[FlashTodoRail] refusal body stream failed: %s", exc)

    def _can_nudge(self, ctx) -> bool:
        return (not self._waiting_or_stopped(ctx) and not self._in_rollback(ctx)
                and ctx.session is not None
                and self._task_events_enabled is not False
                and bool(self._unfinished_todos)
                and self.has_rounds_to_close_and_reply(ctx))

    @staticmethod
    def _waiting_or_stopped(ctx) -> bool:
        if getattr(ctx, "exception", None) is not None or getattr(ctx, "has_force_finish_request", False):
            return True
        get_state = getattr(getattr(ctx, "session", None), "get_state", None)
        return callable(get_state) and bool(get_state(INTERRUPTION_KEY))

    def has_rounds_to_close_and_reply(self, ctx) -> bool:
        iteration = int(getattr(ctx.inputs, "react_iteration", 0) or 0)
        react = getattr(self._agent, "_react_agent", None)
        max_iterations = getattr(getattr(react, "_config", None), "max_iterations", None)
        if iteration <= 0 or not isinstance(max_iterations, int) or max_iterations <= 0:
            if not self._warned_unknown_iteration:
                self._warned_unknown_iteration = True
                logger.warning(
                    "[FlashTodoRail] react iteration unknown (iteration=%s max=%r); todo close nudge disabled",
                    iteration,
                    max_iterations,
                )
            return False
        limit = getattr(getattr(react, "_config", None), "max_iterations_hard_limit", None)
        if isinstance(limit, int) and limit > 0:
            max_iterations = min(max_iterations, limit)
        return iteration <= max_iterations - 2

    def _inject_todo_section(self) -> None:
        """注入 430 todo 纪律段：段内容由 registry._render_todo 统一产出（快照 == 运行时）。

        仅在统一 todo 工具已注册（``self._tools`` 非空）且未被 ``react.disabled_tools``
        禁用时注入，避免「提示词要求调用 todo，但工具不可见」。DisabledToolsRail priority=1
        在本 rail（90）之后才注销禁用工具，故须直接比对 ``disabled_tools`` 配置而非
        读运行中的工具面——门控保持 rail 自己的口径，不套 registry 的 enabled_when。
        """
        builder = self.system_prompt_builder
        if builder is None or not self._tools:
            return
        if _UNIFIED_TODO_NAME in self._disabled_tools:
            # 热禁用：撤下可能残留的 430 段。本 rail 每轮 add_section（upsert），
            # 一旦注入就不会被其它 rail 清除；若只 return 不撤段，todo 从「未禁用」
            # 翻成「禁用」后 430 仍残留，模型会看到「要求调 todo」但工具面已无 todo。
            builder.remove_section(SectionName.TODO)
            return
        language = builder.language
        norm_lang = "cn" if language in ("cn", "zh") else "en"
        ctx = PromptRenderContext(lang=norm_lang)
        for section in _render_todo(ctx):
            builder.add_section(section)

    def update_disabled_tools(self, disabled_tools: list[str] | set[str] | None) -> None:
        """刷新保留实例的禁用工具配置，供后续 reload 接线使用。"""
        self._disabled_tools = set(disabled_tools or [])


# ── 步骤声明守卫的纯函数（S_05 N22）────────────────────────────────────────
# 工具调用不带任务号，判断「模型在做哪一项」只能靠它按规则 1 输出的
# `[当前步骤: <序号> <名称>]`（序号 = todo 列表位置）。声明与进行中项不一致时
# 下一轮追加纠偏提醒；状态仍由模型经 todo(action=modify) 落实，这里不写 todo.json。
# 括号同时接受英文 [] 与中文【】：真机上两种写法都出现过，只是写法差异不应导致漏判。
_STEP_DECL_INDEXED = {
    "cn": re.compile(r"[\[【]当前步骤\s*[:：]\s*#?\s*(\d{1,2})(?:\s*/\s*\d{1,2})?\s+([^\]\】\n]+)[\]】]"),
    "en": re.compile(
        r"[\[【]Current\s+Step\s*[:：]\s*#?\s*(\d{1,2})(?:\s*/\s*\d{1,2})?\s+([^\]\】\n]+)[\]】]",
        re.IGNORECASE,
    ),
}
_STEP_DECL_PLAIN = {
    "cn": re.compile(r"[\[【]当前步骤\s*[:：]\s*([^\]\】\n]+)[\]】]"),
    "en": re.compile(r"[\[【]Current\s+Step\s*[:：]\s*([^\]\】\n]+)[\]】]", re.IGNORECASE),
}
_STALE_WARNING_KEY = "__stale__"
_ADVANCE_NOTICE_KEY = "__advance__"
_STATUS_LABEL = {
    "cn": {"pending": "待办", "in_progress": "进行中", "completed": "已完成", "cancelled": "已取消"},
    "en": {"pending": "pending", "in_progress": "in_progress",
           "completed": "completed", "cancelled": "cancelled"},
}
_STEP_WARNING_TEMPLATES = {
    "cn": {
        "declared_pending": (
            "⚠ 当前步骤与任务卡不一致：你声明的是第 {index} 项「{declared}」（待办），{open_state}。"
            "若第 {index} 项已开始执行，本轮必须在该项工作工具的同一次调用里附带 "
            "todo(action=\"modify\", modify_action=\"update\")，{fix}。"
            "{stay}"
        ),
        "declared_done": (
            "⚠ 当前步骤声明有误：你声明的是第 {index} 项「{declared}」，但它的状态是{status}；"
            "{open_state}。请核对当前步骤的序号，下次声明改回正在执行的步骤。"
        ),
        "declared_unresolved": (
            "⚠ 无法确定你声明的步骤对应哪一项：第 {index} 项是「{row}」，"
            "而你声明的是「{declared}」，名称相近的任务不止一项；{open_state}。"
            "序号是步骤在完整任务列表中的位置（含已完成的项）。"
            "请核对后按 [当前步骤: <序号> <步骤名称>] 重新声明，任务状态暂不改动。"
        ),
        "declared_reminder": (
            "⚠ 第 {index} 项「{declared}」是保存的提醒，不是执行步骤，不能作为当前步骤；"
            "{open_state}。请核对当前步骤的序号，下次声明改回正在执行的步骤。"
        ),
        "stale": (
            "⚠ 任务卡状态可能已过期：「{open}」已连续 {streak} 次工具调用没有更新，"
            "且近期没有对应到它的步骤声明。请核对：若已开始其它步骤，在该步骤工作工具的"
            "同一次调用里附带 todo(action=\"modify\") 更新状态；若仍在执行「{open}」，"
            "无需改动状态，继续执行。"
        ),
        "advance": (
            "已按你的步骤声明切换到第 {index} 项「{declared}」，上一项「{previous}」退回待办。"
            "若「{previous}」确已完成，请在下一次 todo(action=\"modify\", modify_action=\"update\") "
            "里把它标为 completed；尚未完成则保持待办，不要提前标完成。"
        ),
    },
    "en": {
        "declared_pending": (
            "⚠ Current step disagrees with the task card: you declared item {index} "
            "\"{declared}\" (pending), {open_state}. If you have started item {index}, this turn's "
            "work tool call MUST be accompanied by todo(action=\"modify\", modify_action=\"update\") "
            "{fix}. {stay}"
        ),
        "declared_done": (
            "⚠ Current step declaration is wrong: you declared item {index} \"{declared}\", "
            "but it is already {status}; {open_state}. Check the item index and declare the step "
            "you are actually executing next time."
        ),
        "declared_unresolved": (
            "⚠ Cannot tell which task the declared step refers to: item {index} is \"{row}\", "
            "while you declared \"{declared}\", and more than one task has a similar name; "
            "{open_state}. The index is the step's position in the full task list (completed items "
            "included). Check it and declare again as [Current Step: <index> <step name>]. "
            "Task status is left unchanged for now."
        ),
        "declared_reminder": (
            "⚠ Item {index} \"{declared}\" is a saved reminder, not an execution step, so it "
            "cannot be the current step; {open_state}. Check the item index and declare the step "
            "you are actually executing next time."
        ),
        "stale": (
            "⚠ The task card may be stale: \"{open}\" has had {streak} tool calls in a row without "
            "a status update, and recent step declarations did not map to it. Check: if you have "
            "started another step, update the status in the same call as that step's work tool via "
            "todo(action=\"modify\"); if you are still executing \"{open}\", leave the status as is "
            "and continue."
        ),
        "advance": (
            "Switched to item {index} \"{declared}\" as declared; the previous item \"{previous}\" "
            "is back to pending. If \"{previous}\" is fully done, mark it completed in your next "
            "todo(action=\"modify\", modify_action=\"update\"); if not, leave it pending and do not "
            "mark unfinished work completed."
        ),
    },
}


class StepVerdict(NamedTuple):
    open_key: str  # 首个进行中项 id；没有进行中项时为空串
    consistent: bool
    warning: str | None  # 序号越界等无法判定时为 None
    target_index: int | None = None  # 声明确认指向的项在完整列表中的位置；名称有歧义时为 None


# 模型看到的 todo(action=list) 不含已结束项，它按那份列表数出的序号会与完整列表错位。
# 步骤名称用来纠正这种错位，但不能用来否定声明：模型经常改写步骤名称（「阶段3 — P1 封面
# 构图」对应的其实是「逐页构建幻灯片」），名称对不上本身说明不了什么。所以只有名称完整对应
# （文字相互包含）另一项时才按名称定位；仅有一段连续相同的不算，名称有歧义时也不猜。
_DECL_NAME_STRONG_RUN = 4
_DECL_NAME_WORD_RUN = 2
_NAME_EXACT = 2  # 文字相互包含
_NAME_PARTIAL = 1  # 有一段连续相同
_NAME_NONE = 0
_LATIN_WORDS = re.compile(r"[A-Za-z]{2,}\s+[A-Za-z]{2,}")
_ENGLISH_STOPWORDS = frozenset(
    "the and for with from that this these those into onto page by of to in on at is are a an as".split()
)
_STEP_NAME_NOISE = re.compile(r"[\s，。、；：:;,.!?！？（）()【】\[\]「」‘’“”\"'《》<>·—\-_/\\|]+")


def _normalize_step_name(text: str) -> str:
    return _STEP_NAME_NOISE.sub("", text).lower()


def _longest_common_run(left: Sequence[Any], right: Sequence[Any]) -> int:
    """两个序列里最长的连续相同片段长度（字符序列或单词序列）。"""
    best = 0
    row = [0] * (len(right) + 1)
    for left_pos, left_item in enumerate(left, 1):
        diagonal = 0
        for right_pos, right_item in enumerate(right, 1):
            above = row[right_pos]
            row[right_pos] = diagonal + 1 if left_item == right_item else 0
            best = max(best, row[right_pos])
            diagonal = above
    return best


def _step_name_words(text: str) -> list[str]:
    return [
        word for word in re.findall(r"[a-z0-9]+", text.lower())
        if len(word) >= 3 and word not in _ENGLISH_STOPWORDS
    ]


def _name_match_score(row: dict[str, Any], name: str) -> int:
    """声明的步骤名称与任务的匹配程度：2 文字相互包含，1 有一段连续相同，0 无关。"""
    declared = _normalize_step_name(name)
    raw = f"{row.get('content', '')} {row.get('activeForm', '')}"
    content = _normalize_step_name(raw)
    if not declared or not content:
        return _NAME_NONE
    if _LATIN_WORDS.search(name):
        # 英文任务名里「the deck」这类片段到处都有：按去掉虚词后的单词比较。
        declared_words = _step_name_words(name)
        content_words = _step_name_words(raw)
        if not declared_words or not content_words:
            return _NAME_NONE
        if " ".join(declared_words) in " ".join(content_words):
            return _NAME_EXACT
        run = _longest_common_run(declared_words, content_words)
        return _NAME_PARTIAL if run >= _DECL_NAME_WORD_RUN else _NAME_NONE
    if declared in content or content in declared:
        return _NAME_EXACT
    run = _longest_common_run(declared, content)
    return _NAME_PARTIAL if run >= _DECL_NAME_STRONG_RUN else _NAME_NONE


def _resolve_declared_row(rows: list[dict[str, Any]], index: int, name: str) -> int | None:
    """声明确认指向的项在完整列表中的位置；名称有歧义、序号对应的项也对不上时返回 None。

    默认按序号。名称完整对应另一项时以那一项为准（模型看到的 todo(action=list) 不含已结束
    项，它数出的序号会错位）；只有一段连续相同的不算，相近的任务名（「逐页构建封面」与
    「逐页构建内页」）会因此误判。名称同时完整对应多项、序号对应的项又对不上时不猜。
    """
    index_score = _name_match_score(rows[index - 1], name)
    exact = [
        position for position, row in enumerate(rows, 1)
        if position != index and _name_match_score(row, name) == _NAME_EXACT
    ]
    if index_score == _NAME_EXACT:
        return index
    if len(exact) == 1:
        return exact[0]
    if exact:
        return index if index_score else None
    # 只与另一项局部同名（「逐页构建内页」对「逐页构建封面」）不能说明模型在做那一项：
    # 模型经常改写步骤名称，这时序号往往是对的，保留序号。
    return index


def parse_step_declaration(text: str | None, language: str) -> tuple[int | None, str] | None:
    """解析回复里的步骤声明，返回 (序号, 步骤名称)；未带序号时序号为 None；无声明返回 None。"""
    if not text:
        return None
    match = _STEP_DECL_INDEXED[language].search(text)
    if match:
        return int(match.group(1)), match.group(2).strip()
    match = _STEP_DECL_PLAIN[language].search(text)
    if match:
        return None, match.group(1).strip()
    return None


def _step_warning_text(language: str, kind: str, **fields: Any) -> str:
    return _STEP_WARNING_TEMPLATES[language][kind].format(**fields)


def resolve_step_declaration(
    rows: list[dict[str, Any]], index: int, language: str, name: str = "",
) -> StepVerdict:
    """声明序号对应的项是否就是进行中项；不一致时给出纠偏文案。

    `name` 是声明里的步骤名称。模型看到的 todo(action=list) 不含已结束项，序号可能与完整
    列表错位：名称明确指向另一项普通任务时按名称定位（`target_index`），否则仍按序号。
    """
    open_rows = [
        row for row in rows
        if str(row.get("status", "") or "").lower() == "in_progress" and not is_persistent_todo(row)
    ]
    open_contents = [str(row.get("content", "") or "") for row in open_rows]
    open_key = str(open_rows[0].get("id", "")) if open_rows else ""
    if not 1 <= index <= len(rows):
        return StepVerdict(open_key, False, None)
    target_index = _resolve_declared_row(rows, index, name)
    row = rows[target_index - 1] if target_index else rows[index - 1]
    if str(row.get("id", "")) == open_key:
        return StepVerdict(open_key, True, None, target_index or index)
    declared = str(row.get("content", "") or "")
    open_content = open_contents[0] if open_contents else ""
    if language == "cn":
        open_state = (
            f"任务卡进行中的是「{open_content}」" if open_content
            else "任务卡当前没有任何进行中的项"
        )
    else:
        open_state = (
            f"the task card shows \"{open_content}\" as in progress" if open_content
            else "the task card currently has no item in progress"
        )
    status = str(row.get("status", "") or "").lower()
    if target_index is None:
        # 名称同时对应多项、序号对应的项也对不上：不自动改状态，只请模型重新声明。
        warning = _step_warning_text(
            language, "declared_unresolved", index=index, declared=name or declared,
            row=str(rows[index - 1].get("content", "") or ""), open_state=open_state,
        )
    elif is_persistent_todo(row):
        # 提醒不是执行步骤：不把它置为进行中（修改引擎会顺手清掉它的保护标记）。
        warning = _step_warning_text(
            language, "declared_reminder", index=target_index, declared=declared,
            open_state=open_state,
        )
    elif status in ("completed", "cancelled"):
        warning = _step_warning_text(
            language, "declared_done", index=target_index, declared=declared,
            status=_STATUS_LABEL[language].get(status, status), open_state=open_state,
        )
    else:
        if language == "cn":
            fix = (
                f"把「{open_content}」标 completed、第 {target_index} 项置 in_progress"
                if open_content
                else f"把第 {target_index} 项置 in_progress"
            )
            stay = f"若仍在执行「{open_content}」，无需更新状态，下次声明改回它的序号。" if open_content else ""
        else:
            fix = (
                f"marking \"{open_content}\" completed and item {target_index} in_progress"
                if open_content
                else f"setting item {target_index} to in_progress"
            )
            stay = (
                f"If you are still executing \"{open_content}\", do not update the status; "
                f"declare its index next time." if open_content else ""
            )
        warning = _step_warning_text(
            language, "declared_pending", index=target_index, declared=declared,
            open_state=open_state, fix=fix, stay=stay,
        )
    return StepVerdict(open_key, False, warning, target_index)


def _row_status(row: dict[str, Any]) -> str:
    return str(row.get("status", "") or "").lower()


def _todo_action(tool_args: Any) -> str:
    if isinstance(tool_args, str):
        try:
            tool_args = json.loads(tool_args)
        except (TypeError, ValueError):
            return ""
    if not isinstance(tool_args, dict):
        return ""
    return str(tool_args.get("action") or "").strip().lower()


__all__ = ["MODEL_REFUSAL_BODY", "FlashTodoRail", "is_canned_model_refusal"]
