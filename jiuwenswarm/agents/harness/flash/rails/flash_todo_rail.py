# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashTodoRail —— 统一 todo 工具的挂载 rail（原与 UnifiedTodoTool 同文件，拆分迁入）。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, NamedTuple

from openjiuwen.core.foundation.llm import ToolMessage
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

from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    is_todo_close_nudge,
)
from jiuwenswarm.agents.harness.common.rails.todo_close_gate import TodoCloseGate
from jiuwenswarm.agents.harness.common.skip_tool_compat import mark_skipped
from jiuwenswarm.agents.harness.common.tools.todo_resume import is_persistent_todo
from jiuwenswarm.agents.harness.flash.prompt.content.todo import (
    _TODO_DISCIPLINE_CN,
    _TODO_DISCIPLINE_EN,
    _TODO_SECTION_PRIORITY,
)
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
        self._close_gate = TodoCloseGate(_UNIFIED_TODO_NAME)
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
        from openjiuwen.harness.tools import (
            TodoCreateTool,
            TodoGetTool,
            TodoListTool,
            TodoModifyTool,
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
            "create": TodoCreateTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
            "list": TodoListTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
            "get": TodoGetTool(
                self.sys_operation, workspace_dir, language, agent_id, shared_lock
            ),
            # CompatibleTodoModifyTool (installed via install_todo_modify_compat_patch
            # at import time in interface_deep) tolerates deleted/canceled status
            # variants from clients.
            "modify": TodoModifyTool(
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

    async def before_invoke(self, ctx) -> None:
        reset_todo_binding()
        if "create" in self.engines and ctx.session is not None:
            self.engines["create"].reset_invoke_marker(ctx.session.get_session_id())
        self._close_gate.reset()
        self._refusal_scrub.reset()
        self._open_todos = []
        self._unfinished_todos = []
        self._todo_revision = -1
        self._reset_step_guard()
        # 任务段按请求（前端任务栈按流）计数，跨请求不沿用。
        self._reset_task_segments()

    async def before_model_call(self, ctx) -> None:
        # 每轮从 ctx.agent 现取活 builder（评审 D3）：热重载重建 builder 时用旧实例会把
        # todo@430 写进旧 builder。
        builder = getattr(getattr(ctx, "agent", None), "system_prompt_builder", None) or self.system_prompt_builder
        if builder is not None:
            self.system_prompt_builder = builder
        self._inject_todo_section()
        if self._waiting_or_stopped(ctx):
            return
        self._inject_step_warning()
        can_nudge = self._can_nudge(ctx)
        await self._close_gate.arm(ctx.session, can_nudge=can_nudge)
        # 待办 hold 会吞掉整段正文。它没挂上时（不能催办，或催办已经用过），
        # 只挂住仍可能是拒答的短前缀，避免原文和停止提示拼在一起。
        if not can_nudge or self._close_gate.used:
            await self._refusal_scrub.arm(ctx.session)

    async def after_model_call(self, ctx) -> None:
        prepare_todo_batch(ctx)
        if self._waiting_or_stopped(ctx):
            await self._close_gate.finish(ctx.session, dropped=False)
            await self._refusal_scrub.finish(ctx.session, dropped=False)
            return
        if self._replace_canned_refusal(ctx):
            # 先丢掉挂起的拒答原文，再写提示。顺序反了会被同一次 hold 一起丢掉。
            await self._close_gate.finish(ctx.session, dropped=True)
            await self._refusal_scrub.finish(ctx.session, dropped=True)
            # 进行中的待办会把后续正文收进任务卡。先收口，停止提示才落在回答气泡。
            await self._close_open_task_segment(ctx.session)
            await self._emit_refusal_body(ctx.session)
            return
        dropped = False
        try:
            dropped = self._close_gate.attach(
                getattr(ctx.inputs, "response", None), can_nudge=self._can_nudge(ctx)
            )
            if dropped:
                logger.info(
                    "[FlashTodoRail] todo close nudge: unfinished=%s",
                    [todo_id for todo_id, _ in self._unfinished_todos],
                )
        finally:
            await self._close_gate.finish(ctx.session, dropped=dropped)
            await self._refusal_scrub.finish(ctx.session, dropped=False)
        if not dropped and ctx.session is not None:
            await self._track_step_declaration(ctx)
        response = getattr(ctx.inputs, "response", None)
        if dropped or ctx.session is None:
            return
        if int(getattr(ctx.inputs, "react_iteration", 0) or 0) <= 0 or not self._unfinished_todos:
            return
        if response is None or getattr(response, "tool_calls", None):
            return
        if (getattr(response, "finish_reason", None) == "length"
                or not str(getattr(response, "content", "") or "").strip()):
            return
        remaining = ", ".join(f"{todo_id} ({meta['status']})" for todo_id, meta in self._unfinished_todos)
        suffix = f"\n\n本轮仍未完成的待办：{remaining}。这些待办尚未确认完成，本轮执行已结束。"
        response.content += suffix
        await self._write_control(ctx.session, "llm_output", {"content": suffix, "result_type": "answer"})

    async def before_tool_call(self, ctx) -> None:
        bind_todo_batch(ctx, self.engines.get("modify"))
        if not isinstance(ctx.inputs, ToolCallInputs) or not is_todo_close_nudge(ctx.inputs.tool_call):
            return
        remaining = "\n".join(
            f"- id={todo_id} status={meta['status']} content={meta.get('content', '')}"
            for todo_id, meta in self._unfinished_todos
        )
        msg = (
            "[TODO_CLOSE_REQUIRED] 本轮仍有未完成的工作。能继续时请实际调用工具执行，"
            "真实完成后再用 todo(action=modify) 更新状态；不要只更新状态来冒充完成。"
            "如果需要用户补充信息、确认或确实无法继续，请明确说明阻塞及未完成内容，保留真实状态。"
            "这次只提醒一次。上一轮正文未送达用户，下一轮应完整回复，不能引用它。\n"
            + remaining
        )
        mark_skipped(ctx)
        ctx.inputs.tool_result = msg
        ctx.inputs.tool_msg = ToolMessage(
            content=msg, tool_call_id=str(getattr(ctx.inputs.tool_call, "id", "") or "")
        )

    async def after_tool_call(self, ctx) -> None:
        if not isinstance(ctx.inputs, ToolCallInputs) or ctx.inputs.tool_name != _UNIFIED_TODO_NAME:
            if isinstance(ctx.inputs, ToolCallInputs):
                # 首个工作工具补发任务段 start（create 轮自动置进行中的首项、续跑会话都走这里）。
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
        await self._apply_rows(
            ctx.session, rows, prev_rows,
            defer_start=_todo_action(ctx.inputs.tool_args) == "create",
        )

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
        self._unfinished_todos = [
            (row["id"], {"content": row.get("content", ""), "status": row["status"]})
            for row in rows if row.get("status") in ("pending", "in_progress") and not is_persistent_todo(row)
        ]

    # ── 步骤声明守卫（S_05 N22）：检测 + 自动纠正，失败退回提醒 ──────────────
    def _reset_step_guard(self) -> None:
        self._todo_rows: list[dict[str, Any]] = []
        self._rows_loaded = False
        self._pending_step_warning: str | None = None
        self._pending_warning_key: tuple[str, Any] | None = None
        self._step_warning_rounds = 0
        self._step_warned: set[tuple[str, int]] = set()
        self._last_declaration_consistent: bool | None = None
        self._work_tool_streak = 0
        self._stale_warned: set[str] = set()

    # ── 任务段事件（S_05 N23）：task.start / task.complete / task.update ──────
    # relay-claw 把正文归进任务卡要两个条件同时成立：task.start 打开任务段，且
    # task.update 快照里有进行中项（否则它会剥掉正文上的任务上下文）。这里只把
    # 任务状态映射成事件，不改写任务文件；TaskPlan 同步与推进提醒仍不启用。
    def _reset_task_segments(self) -> None:
        self._task_started: set[str] = set()
        self._task_started_at: dict[str, float] = {}
        self._task_closed: set[str] = set()

    async def _ensure_rows_loaded(self, session: Any) -> bool:
        """本 invoke 首次需要任务列表时读一次；没有列表或读取失败返回 False。"""
        if not self._todo_rows and not self._rows_loaded:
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
        return bool(self._todo_rows)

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
            if status in ("completed", "cancelled"):
                await self._close_task(session, row, index, total, prev_status.get(todo_id), status)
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

    def _guard_language(self) -> str:
        language = getattr(self.system_prompt_builder, "language", None) or "cn"
        return "cn" if language in ("cn", "zh") else "en"

    async def _track_step_declaration(self, ctx) -> None:
        """把本轮回复里的步骤声明与任务卡进行中项比对，不一致时挂起纠偏提醒。"""
        response = getattr(ctx.inputs, "response", None)
        parsed = parse_step_declaration(
            getattr(response, "content", None), self._guard_language(),
        )
        if parsed is None:
            return
        index, _ = parsed
        if index is None:
            # 未带序号无法判定；陈旧兜底按「声明未对应到进行中项」处理。
            self._last_declaration_consistent = None
            return
        # 续跑场景：本 invoke 还没碰过 todo，先读一次列表再比对。
        if not await self._ensure_rows_loaded(ctx.session):
            return
        if not self._todo_rows:
            return
        verdict = resolve_step_declaration(self._todo_rows, index, self._guard_language())
        if verdict.warning is None:
            if verdict.consistent:
                self._last_declaration_consistent = True
                self._clear_step_warning()
            return
        self._last_declaration_consistent = False
        declared = self._todo_rows[index - 1]
        if (_row_status(declared) == "pending"
                and await self._auto_advance_declaration(ctx.session, index)):
            # 模型已声明在做第 index 项：状态与任务段同步切过去，后续正文归进正确的任务卡。
            self._last_declaration_consistent = True
            self._clear_step_warning()
            return
        key = (verdict.open_key, index)
        if key in self._step_warned:
            return
        self._step_warned.add(key)
        self._pending_step_warning = verdict.warning
        self._pending_warning_key = key
        self._step_warning_rounds = 0
        logger.info(
            "[FlashTodoRail] step guard mismatch: open=%s declared_index=%s",
            verdict.open_key or "<none>",
            index,
        )

    async def _auto_advance_declaration(self, session: Any, index: int) -> bool:
        """按模型的步骤声明落实切换：原进行中项标 completed、第 index 项置 in_progress。

        只落实模型已经声明的切换，不按顺序推进。修改引擎缺失、调用异常或回执里没有
        可用快照时返回 False，由调用方退回「只提醒」；已结束的声明项不走这里。
        """
        modify = self.engines.get("modify")
        if modify is None or session is None:
            return False
        if not self._auto_advance_allowed(index):
            return False
        prev_rows = list(self._todo_rows)
        updates = [
            {"id": str(row.get("id", "")), "status": "completed"}
            for row in prev_rows
            if _row_status(row) == "in_progress" and not is_persistent_todo(row)
        ]
        updates.append({"id": str(prev_rows[index - 1].get("id", "")), "status": "in_progress"})
        try:
            result = await modify.invoke({"action": "update", "todos": updates}, session=session)
        except Exception as exc:
            logger.warning("[FlashTodoRail] step guard auto-advance failed: %s", exc)
            return False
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
        for todo_id, meta in self._open_todos:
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

    def _warning_still_valid(self, key: tuple[str, Any]) -> bool:
        """注入前按最新任务卡复核：上一轮工具调用可能已经把状态改对了。"""
        if key[0] == _STALE_WARNING_KEY:
            return key[1] in {todo_id for todo_id, _ in self._open_todos}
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
        if key[0] == _STALE_WARNING_KEY:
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
        if session is None or not self._open_todos:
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
        return (not self._waiting_or_stopped(ctx) and ctx.session is not None
                and bool(self._unfinished_todos) and self._has_rounds_to_close_and_reply(ctx))

    @staticmethod
    def _waiting_or_stopped(ctx) -> bool:
        if getattr(ctx, "exception", None) is not None or getattr(ctx, "has_force_finish_request", False):
            return True
        get_state = getattr(getattr(ctx, "session", None), "get_state", None)
        return callable(get_state) and bool(get_state(INTERRUPTION_KEY))

    def _has_rounds_to_close_and_reply(self, ctx) -> bool:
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
_STEP_DECL_INDEXED = {
    "cn": re.compile(r"\[当前步骤\s*[:：]\s*#?\s*(\d{1,2})(?:\s*/\s*\d{1,2})?\s+([^\]\n]+)\]"),
    "en": re.compile(
        r"\[Current\s+Step\s*[:：]\s*#?\s*(\d{1,2})(?:\s*/\s*\d{1,2})?\s+([^\]\n]+)\]",
        re.IGNORECASE,
    ),
}
_STEP_DECL_PLAIN = {
    "cn": re.compile(r"\[当前步骤\s*[:：]\s*([^\]\n]+)\]"),
    "en": re.compile(r"\[Current\s+Step\s*[:：]\s*([^\]\n]+)\]", re.IGNORECASE),
}
_STALE_WARNING_KEY = "__stale__"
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
        "stale": (
            "⚠ 任务卡状态可能已过期：「{open}」已连续 {streak} 次工具调用没有更新，"
            "且近期的步骤声明没有对应到它。请核对：若已开始其它步骤，在该步骤工作工具的"
            "同一次调用里附带 todo(action=\"modify\") 更新状态；若仍在执行「{open}」，"
            "无需改动状态，继续执行。"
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
        "stale": (
            "⚠ The task card may be stale: \"{open}\" has had {streak} tool calls in a row without "
            "a status update, and recent step declarations did not map to it. Check: if you have "
            "started another step, update the status in the same call as that step's work tool via "
            "todo(action=\"modify\"); if you are still executing \"{open}\", leave the status as is "
            "and continue."
        ),
    },
}


class StepVerdict(NamedTuple):
    open_key: str  # 首个进行中项 id；没有进行中项时为空串
    consistent: bool
    warning: str | None  # 序号越界等无法判定时为 None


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
    rows: list[dict[str, Any]], index: int, language: str,
) -> StepVerdict:
    """声明序号对应的项是否就是进行中项；不一致时给出纠偏文案。"""
    open_rows = [
        row for row in rows
        if str(row.get("status", "") or "").lower() == "in_progress" and not is_persistent_todo(row)
    ]
    open_contents = [str(row.get("content", "") or "") for row in open_rows]
    open_key = str(open_rows[0].get("id", "")) if open_rows else ""
    if not 1 <= index <= len(rows):
        return StepVerdict(open_key, False, None)
    row = rows[index - 1]
    if str(row.get("id", "")) == open_key:
        return StepVerdict(open_key, True, None)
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
    if status in ("completed", "cancelled"):
        warning = _step_warning_text(
            language, "declared_done", index=index, declared=declared,
            status=_STATUS_LABEL[language].get(status, status), open_state=open_state,
        )
    else:
        if language == "cn":
            fix = (
                f"把「{open_content}」标 completed、第 {index} 项置 in_progress" if open_content
                else f"把第 {index} 项置 in_progress"
            )
            stay = f"若仍在执行「{open_content}」，无需更新状态，下次声明改回它的序号。" if open_content else ""
        else:
            fix = (
                f"marking \"{open_content}\" completed and item {index} in_progress" if open_content
                else f"setting item {index} to in_progress"
            )
            stay = (
                f"If you are still executing \"{open_content}\", do not update the status; "
                f"declare its index next time." if open_content else ""
            )
        warning = _step_warning_text(
            language, "declared_pending", index=index, declared=declared,
            open_state=open_state, fix=fix, stay=stay,
        )
    return StepVerdict(open_key, False, warning)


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
