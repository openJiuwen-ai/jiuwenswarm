# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Execution-only view of the existing Todo transaction. No second file or writer."""

from openjiuwen.harness.tools.todo import TodoCreateTool, TodoGetTool, TodoListTool
from openjiuwen.harness.tools.todo_store import current_transaction

from jiuwenswarm.agents.harness.common.tools.todo_compat import CompatibleTodoModifyTool
from jiuwenswarm.agents.harness.common.tools.todo_resume import is_persistent_todo


class _ExecutionOnly:
    execution_only = True

    async def _load_todos(self, session_id):
        items = await super()._load_todos(session_id)
        # Keep the authoritative snapshot for recovery. Only tool operations see this view.
        if current_transaction(self, session_id) is None:
            return items
        return [item for item in items if not is_persistent_todo(item)]

    async def _save_todos(self, session_id, todos):
        tx = current_transaction(self, session_id)
        if tx is None:
            raise RuntimeError("Flash execution edits require a Todo transaction")
        if any(is_persistent_todo(item) for item in todos):
            raise ValueError("Personal reminders cannot be added to the execution plan")
        hidden = [row for row in tx.snapshot.todos if is_persistent_todo(row)]
        ids = {item.id for item in todos}
        if any(row["id"] in ids for row in hidden):
            raise ValueError("Task ID is unavailable. Choose a different ID.")
        await super()._save_todos(session_id, todos)
        # Preserve opaque legacy records, including completed entries, on every CAS retry.
        if hidden:
            tx.pending.extend(hidden)


class FlashCreateTool(_ExecutionOnly, TodoCreateTool):
    async def _create_from_list(self, session_id, todos_data, *, generation_token=None, plan_action=None):
        tx = current_transaction(self, session_id)
        if tx is not None and plan_action is None and not any(
            not is_persistent_todo(row) and row.get("status", "pending") in ("pending", "in_progress")
            for row in tx.snapshot.todos
        ):
            plan_action = "new"
        return await super()._create_from_list(
            session_id, todos_data, generation_token=generation_token, plan_action=plan_action,
        )


class FlashListTool(_ExecutionOnly, TodoListTool):
    pass


class FlashGetTool(_ExecutionOnly, TodoGetTool):
    pass


class FlashModifyTool(_ExecutionOnly, CompatibleTodoModifyTool):
    pass
