# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Concurrent-safe rail subclasses that pre-check resource_mgr before add_tool.

When multiple concurrent agents share the same bot_id/service_id (e.g. load test
with ``--shards 1``), their rails register the same tools (same resource_id).
Only the first agent's ``add_tool`` succeeds; the rest get "resource already
exist" ERROR logs (~1560 lines per 60-concurrent run).

These subclasses override ``init()`` to check ``Runner.resource_mgr.get_tool()``
*before* calling ``add_tool``, skipping the registration when the tool already
exists.  Tool cards are still added to the agent's own ``ability_manager`` so
the agent can use them.
"""

from __future__ import annotations

import logging
import time
import hashlib
import json
from copy import copy

from openjiuwen.core.runner import Runner
from openjiuwen.harness.rails import SysOperationRail
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
from openjiuwen.harness.rails.task_planning_rail import TaskPlanningRail
from openjiuwen.harness.schema.task import TaskPlan
from openjiuwen.harness.tools import BashTool
from openjiuwen.harness.tools.filesystem import (
    EditFileTool,
    GlobTool,
    GrepTool,
    ListDirTool,
    ReadFileTool,
    WriteFileTool,
)
from openjiuwen.harness.tools.todo import (
    TodoCreateTool,
    TodoItem,
    TodoListTool,
    TodoModifyTool,
    TodoStatus,
)
from openjiuwen.harness.workspace.workspace import WorkspaceNode

from jiuwenswarm.agents.harness.common.read_file_image_support import (
    build_read_file_image_kwargs,
)
from jiuwenswarm.agents.harness.common.tools.todo_resume import is_persistent_todo

logger = logging.getLogger(__name__)

_TODO_WRITE_TOOLS = frozenset({"todo_create", "todo_modify"})


class _TodoBindingMismatchError(RuntimeError):
    """A registered todo tool belongs to a different binding."""


class ConcurrentSafeSysOperationRail(SysOperationRail):
    """SysOperationRail subclass that skips duplicate tool registration."""

    def init(self, agent) -> None:
        lang = getattr(agent.system_prompt_builder, "language", None) or "cn"
        agent_id = getattr(getattr(agent, "card", None), "id", None)
        workspace_path = str(self.workspace.root_path) if self.workspace else None

        def resolve_enable_read_image_multimodal() -> bool:
            # ReadFileTool 在每次 read_file 调用时回调 resolver，跟随模型热切换；
            # rail 构造时的 deep_config 值只是初始态，不是最终能力结论。
            value = self._enable_read_image_multimodal
            if value is None:
                deep_config = getattr(agent, "deep_config", None)
                value = getattr(deep_config, "enable_read_image_multimodal", False)
            return bool(value)

        read_tool = ReadFileTool(
            self.sys_operation,
            lang,
            agent_id,
            **build_read_file_image_kwargs(
                resolve_enable_read_image_multimodal,
                enable_image_multimodal=resolve_enable_read_image_multimodal(),
            ),
        )
        write_tool = WriteFileTool(self.sys_operation, lang, agent_id, workspace_path=workspace_path)
        edit_tool = EditFileTool(self.sys_operation, lang, agent_id, workspace_path=workspace_path)
        glob_tool = GlobTool(self.sys_operation, lang, agent_id)
        list_dir_tool = ListDirTool(self.sys_operation, lang, agent_id)
        grep_tool = GrepTool(self.sys_operation, lang, agent_id)
        bash_tool = BashTool(self.sys_operation, lang, agent_id=agent_id)

        self.tools = [
            read_tool,
            write_tool,
            edit_tool,
            glob_tool,
            list_dir_tool,
            grep_tool,
            bash_tool,
        ]

        new_tools = [
            t for t in self.tools
            if Runner.resource_mgr.get_tool(t.card.id) is None
        ]
        if new_tools:
            Runner.resource_mgr.add_tool(new_tools)

        for tool in self.tools:
            agent.ability_manager.add(tool.card)


# Alias for FileSystemRail naming in configs / legacy docs.
ConcurrentSafeFileSystemRail = ConcurrentSafeSysOperationRail


def _tp_light_skip_refresh(ctx) -> bool:
    """[PERF] 轻量开关下,内存无 task_plan 时跳过磁盘 todo 刷新。"""
    import os as _os
    raw = (_os.getenv("JIUWENCLAW_ADAPTER_CKPT_LIGHT") or "").strip().lower()
    if raw not in {"1", "true", "yes", "on"}:
        return False
    try:
        if ctx.session is None or ctx.agent is None:
            return False
        state = ctx.agent.load_state(ctx.session)
        return getattr(state, "task_plan", None) is None
    except Exception:  # noqa: BLE001 - 判定失败走原路径
        return False


class ConcurrentSafeTaskPlanningRail(TaskPlanningRail):
    """TaskPlanningRail subclass that checks resource_mgr before add_tool.

    Hardens todo↔TaskPlan consistency around permission interrupts:
    - refresh TaskPlan from disk after todo writes
    - on each outer iteration: sync plan→disk first, then refresh from disk
      (so in-memory mark_completed is not wiped by stale PENDING todos)
    - clear TaskPlan on interrupt so stale bridge cannot drive OuterLoop
    - never let ``_sync_todos_from_plan`` downgrade a completed todo
    """

    # Never hand this rail instance to general-purpose subagents. A shared
    # instance would be re-initialized by the subagent's _ensure_initialized
    # (init_rail rebinds self.tools / _state_agent to the child), so the
    # parent's TaskPlanningRail.before_invoke then resets the wrong tool
    # instance's ``_created_in_invoke`` marker — the parent's executing
    # todo_create stays "already rebuilt" for every later round, each new
    # task list gets rejected (or appended via todo_modify instead), and
    # stale task lists accumulate/display across rounds.
    inherit_to_subagents = False

    def init(self, agent) -> None:
        from openjiuwen.harness.deep_agent import DeepAgent
        from openjiuwen.core.foundation.tool import ToolCard

        if not (
            isinstance(agent, DeepAgent)
            and agent.deep_config
            and hasattr(agent, "ability_manager")
        ):
            return

        self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        self._state_agent = agent

        if not self.sys_operation:
            self.set_sys_operation(agent.deep_config.sys_operation)
        if not self.workspace:
            self.set_workspace(agent.deep_config.workspace)

        workspace_dir = str(self.workspace.get_node_path(WorkspaceNode.TODO))
        agent_id = getattr(getattr(agent, "card", None), "id", None)
        language = self.system_prompt_builder.language if self.system_prompt_builder else "cn"
        fs = self.sys_operation.fs()
        # Tools retain their filesystem client and workspace. Include both
        # bindings in the process-local registry ID, not only the agent ID.
        binding = hashlib.sha256(
            json.dumps([workspace_dir, id(fs)]).encode("utf-8")
        ).hexdigest()[:24]
        scoped_agent_id = f"{agent_id or 'todo'}_{binding}"

        def matches_binding(tool):
            return tool.workspace == workspace_dir and tool.fs is fs

        tool_configs = [
            (TodoCreateTool, False),
            (TodoListTool, False),
            (TodoModifyTool, False),
        ]

        existing_tools = []
        stale_abilities = []
        for ability in agent.ability_manager.list():
            if isinstance(ability, ToolCard):
                tool_instance = Runner.resource_mgr.get_tool(tool_id=ability.id)
                if tool_instance:
                    for i, (tool_class, found) in enumerate(tool_configs):
                        if isinstance(tool_instance, tool_class):
                            if not matches_binding(tool_instance):
                                stale_abilities.append(ability.name)
                                break
                            tool_configs[i] = (tool_class, True)
                            existing_tools.append(tool_instance)
                            break

        tools = existing_tools.copy()
        # 记账本 rail 绑定的全局条目：todo 工具的注册 id 内嵌 binding（含
        # id(fs)），每实例唯一且无人复用；不注销会经 tool.sys_operation 钉住
        # 整棵会话对象图。复用命中（binding 一致）的条目同样记账——close 时
        # 按 rail_binders 计数递减，最后一个持有者才真正移除。
        self._registered_tool_ids = list(getattr(self, "_registered_tool_ids", []))
        try:
            new_tools = []
            for tool_class, found in tool_configs:
                if not found:
                    new_tool = tool_class(self.sys_operation, workspace_dir, language, scoped_agent_id)
                    registered_tool = Runner.resource_mgr.get_tool(new_tool.card.id)
                    if registered_tool is not None:
                        if not isinstance(registered_tool, tool_class) or not matches_binding(registered_tool):
                            raise _TodoBindingMismatchError(f"Todo tool binding mismatch: {new_tool.card.id}")
                        binders = getattr(registered_tool, "rail_binders", None) or set()
                        binders.add(id(self))
                        registered_tool.rail_binders = binders
                        tools.append(registered_tool)
                        if registered_tool.card.id not in self._registered_tool_ids:
                            self._registered_tool_ids.append(registered_tool.card.id)
                        continue
                    new_tools.append(new_tool)
                    tools.append(new_tool)
            # Validate every binding before changing either registry or
            # abilities, so a late mismatch leaves initialization untouched.
            for name in stale_abilities:
                agent.ability_manager.remove(name)
            for tool in new_tools:
                Runner.resource_mgr.add_tool(tool)
                tool.rail_binders = {id(self)}
                if tool.card.id not in self._registered_tool_ids:
                    self._registered_tool_ids.append(tool.card.id)
            for tool in tools:
                agent.ability_manager.add(tool.card)
            self.tools = tools
        except _TodoBindingMismatchError:
            logger.exception("ConcurrentSafeTaskPlanningRail: todo binding conflict")
            raise
        except Exception as exc:
            logger.warning("ConcurrentSafeTaskPlanningRail: failed to add tool, error: %s", exc)

    def close(self) -> None:
        """Deregister this rail's globally registered todo tools (adapter teardown).

        init() 注册进 Runner.resource_mgr 的 todo 工具 id 内嵌 binding（含
        id(fs)），每实例唯一且无人复用，adapter 释放后这些全局条目会经
        ``tool.sys_operation`` 钉住整棵会话对象图。注册条目按 ``rail_binders``
        （绑定过的 rail 身份集合）计数：存在其他 rail 仍绑定时只摘除自己、
        不移除条目；最后一个持有者关闭时才逐条 remove_tool。幂等：可重复调用。
        """
        ids = list(getattr(self, "_registered_tool_ids", []) or [])
        if not ids:
            return
        removed = 0
        for tool_id in ids:
            try:
                tool = Runner.resource_mgr.get_tool(tool_id)
                binders = getattr(tool, "rail_binders", None) or set()
                binders.discard(id(self))
                if tool is not None:
                    tool.rail_binders = binders
                if not binders:
                    Runner.resource_mgr.remove_tool(tool_id)
                    removed += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不中止
                logger.warning(
                    "[ConcurrentSafeRails] todo tool deregister failed: id=%s error=%s",
                    tool_id, exc,
                )
        self._registered_tool_ids = []
        if removed:
            logger.info(
                "[ConcurrentSafeRails] todo tools deregistered: removed=%d/%d",
                removed, len(ids),
            )

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        # Tool callbacks run on the inner ReActAgent; TaskPlan belongs to
        # the DeepAgent that initialized this rail. Do not mutate shared ctx.
        if not callable(getattr(ctx.agent, "load_state", None)):
            state_agent = getattr(self, "_state_agent", None)
            if not callable(getattr(state_agent, "load_state", None)) or not callable(
                getattr(state_agent, "save_state", None)
            ):
                return
            ctx = copy(ctx)
            ctx.agent = state_agent
        await super().after_tool_call(ctx)
        if not isinstance(ctx.inputs, ToolCallInputs):
            return
        tool_name = ctx.inputs.tool_name or ""
        if tool_name not in _TODO_WRITE_TOOLS:
            return
        # Always re-read disk: interrupt leaves file unchanged; successful
        # writes update file first. Do not gate on tool_result — resume paths
        # may fire after_tool_call with an empty result even after a real write.
        await self._refresh_task_plan_from_todos(ctx)

    async def after_task_iteration(self, ctx: AgentCallbackContext) -> None:
        """Keep TaskPlan aligned with disk; clear it on interrupt.

        Order matters: OuterLoop may ``mark_completed`` in memory before this
        hook runs. Sync plan→disk *first* so that completion lands on
        ``todo.json``; only then refresh TaskPlan from disk. Refreshing first
        used to overwrite in-memory completions with stale PENDING todos and
        left the outer loop replaying the same query forever.
        """
        from jiuwenswarm.agents.harness.common.rails.sensitive_text_recovery_rail import (
            ROLLBACK_COUNT_EXTRA_KEY,
        )
        from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import turn_extra

        if ROLLBACK_COUNT_EXTRA_KEY in turn_extra(ctx):
            return
        if self._iteration_interrupted(ctx):
            await self._clear_task_plan(ctx)
            logger.info(
                "ConcurrentSafeTaskPlanningRail: cleared TaskPlan after interrupt "
                "(skip stale bridge/sync)"
            )
            return

        await super().after_task_iteration(ctx)
        # [PERF] 轻量模式:内存中无 task_plan 时跳过磁盘 todo.json 刷新
        # (实测 _refresh 每迭代 62ms 均值/739ms 峰值,PVC 文件读)。
        # 语义:todo 流(有 plan)不受影响;仅"无 plan 且高并发"场景跳过
        # 一次本会返回空的磁盘读。env JIUWENCLAW_ADAPTER_CKPT_LIGHT=1 开。
        if _tp_light_skip_refresh(ctx):
            return
        await self._refresh_task_plan_from_todos(ctx)

    async def _sync_todos_from_plan(self, ctx: AgentCallbackContext) -> None:
        """Sync TaskPlan -> todo.json, but never downgrade completed todos."""
        if ctx.session is None:
            return

        state = ctx.agent.load_state(ctx.session)  # type: ignore[attr-defined]
        plan = state.task_plan
        if plan is None or len(plan.tasks) == 0:
            return

        tool = self._find_todo_tool()
        if tool is None:
            return

        session_id = ctx.session.get_session_id()

        from openjiuwen.harness.tools.todo_store import bind_todo_batch, transact
        bind_todo_batch(ctx, tool)

        async def apply():
            try:
                todos = await tool.read_todos(session_id)
            except Exception:
                logger.debug("ConcurrentSafeTaskPlanningRail: no todos for sync")
                return

            if not todos:
                return

            status_by_task_id = {
                task.id: task.status
                for task in plan.tasks
            }
            changed = False
            skipped_terminal_overwrite = 0

            for todo in todos:
                if is_persistent_todo(todo):
                    continue
                desired = status_by_task_id.get(todo.id)
                if desired is None or todo.status == desired:
                    continue
                if todo.status in (TodoStatus.COMPLETED, TodoStatus.CANCELLED):
                    skipped_terminal_overwrite += 1
                    continue
                todo.status = desired
                changed = True

            if skipped_terminal_overwrite:
                logger.info(
                    "ConcurrentSafeTaskPlanningRail: skipped %d terminal todo overwrite(s)",
                    skipped_terminal_overwrite,
                )

            if not changed:
                return

            await tool.write_todos(session_id, todos)
            logger.info(
                "ConcurrentSafeTaskPlanningRail: synced %d todos from TaskPlan",
                len(todos),
            )

        await transact(tool, session_id, apply)

    async def _refresh_task_plan_from_todos(self, ctx: AgentCallbackContext) -> None:
        """Overwrite TaskPlan from persisted todos."""
        if ctx.session is None:
            return

        tool = self._find_todo_tool()
        if tool is None:
            return

        agent = ctx.agent
        if agent is None or not hasattr(agent, "load_state") or not hasattr(agent, "save_state"):
            return

        session_id = ctx.session.get_session_id()
        try:
            todos = await tool.load_todos(session_id)
        except Exception:
            logger.debug(
                "ConcurrentSafeTaskPlanningRail: refresh TaskPlan skipped, load_todos failed"
            )
            return

        if not getattr(getattr(todos, "snapshot", None), "read_authoritative", True):
            return
        if not todos:
            if getattr(getattr(todos, "snapshot", None), "versioned", False):
                await self._clear_task_plan(ctx)
            return
        execution_todos = [todo for todo in todos if not is_persistent_todo(todo)]
        if not execution_todos:
            await self._clear_task_plan(ctx)
            return

        plan_tasks = [self._todo_to_task_item(todo) for todo in execution_todos]
        in_progress = next(
            (task for task in plan_tasks if task.status == TodoStatus.IN_PROGRESS),
            None,
        )

        state = agent.load_state(ctx.session)
        if state.task_plan is None:
            state.task_plan = TaskPlan(
                goal="refreshed from todo list",
                tasks=plan_tasks,
                current_task_id=in_progress.id if in_progress else None,
            )
        else:
            state.task_plan.tasks = plan_tasks
            state.task_plan.current_task_id = in_progress.id if in_progress else None

        agent.save_state(ctx.session, state)

        logger.info(
            "ConcurrentSafeTaskPlanningRail: refreshed TaskPlan from todos (%s)",
            state.task_plan.get_progress_summary(),
        )

    async def _clear_task_plan(self, ctx: AgentCallbackContext) -> None:
        if ctx.session is None:
            return
        agent = ctx.agent
        if agent is None or not hasattr(agent, "load_state") or not hasattr(agent, "save_state"):
            return
        state = agent.load_state(ctx.session)
        if state.task_plan is None:
            return
        state.task_plan = None
        agent.save_state(ctx.session, state)

    @staticmethod
    def _iteration_interrupted(ctx: AgentCallbackContext) -> bool:
        inputs = ctx.inputs
        result = getattr(inputs, "result", None)
        return isinstance(result, dict) and result.get("result_type") == "interrupt"

    @staticmethod
    def _todo_to_task_item(todo: TodoItem) -> TodoItem:
        """Return a copy of a persisted TodoItem for inclusion in TaskPlan."""
        return todo.model_copy(deep=True)


__all__ = [
    "ConcurrentSafeFileSystemRail",
    "ConcurrentSafeSysOperationRail",
    "ConcurrentSafeTaskPlanningRail",
]
