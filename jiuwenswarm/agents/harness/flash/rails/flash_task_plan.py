# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""One Flash invocation's accepted task state and acknowledged publication progress."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from openjiuwen.core.session.stream import OutputSchema

from jiuwenswarm.common.flash_task_snapshot import TASK_STATUSES, execution_rows, task_update

logger = logging.getLogger(__name__)


class UncertainTaskWrite(NamedTuple):
    """The failed frame may already have reached the queue. Preserve the two-field publisher contract."""

    written: int
    first_unconfirmed: int


@dataclass
class FlashTaskPlan:
    session_id: str
    request_id: str
    generation: str | None
    publish: Any
    plan_id: str | None = None
    revision: int = -1
    rows: list[dict] = field(default_factory=list)
    written_revision: int = -1
    active: bool = True
    reliable: bool = True
    work_iteration: int | None = None
    dirty: bool = False
    touched: set[str] = field(default_factory=set)
    retired: set[str] = field(default_factory=set)
    # At most one in-progress item is allowed by the engine. The number changes on reopen.
    segment: int = 0
    opened: dict[str, tuple[int, float]] = field(default_factory=dict)
    written_edges: set[tuple[int, str, str]] = field(default_factory=set)
    pending_edges: list[tuple[tuple[int, str, str], OutputSchema]] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def owns(self, session) -> bool:
        return self.active and session is not None and self.session_id == session.get_session_id()

    def summary(self) -> dict | None:
        if not self.reliable or not self.active:
            return None
        rows = [row for row in self.rows if row["id"] in self.touched]
        unfinished = [row["id"] for row in rows if row["status"] in ("pending", "in_progress")]
        counts = {status: sum(row["status"] == status for row in rows) for status in TASK_STATUSES}
        return {
            "outcome": "closed_unconfirmed" if unfinished else "completed" if rows else "no_todos",
            "unfinished_todo_ids": unfinished,
            "todo_summary": {"total": len(rows), **counts},
            "todo_verdicts": [
                {"todo_id": row["id"], "verdict": "unconfirmed" if row["id"] in unfinished else "completed",
                 "source": "model", "reason": row["status"]}
                for row in rows if row["status"] != "cancelled"
            ],
        }

    def _start(self, row, index, batch):
        key = row["id"]
        if key in self.opened:
            return
        self.segment += 1
        self.opened[key] = self.segment, time.monotonic()
        self._edge("task.start", row, self.segment, batch, task_index=index, total_tasks=len(self.rows))

    def _finish(self, row, batch, succeeded=False):
        opened = self.opened.pop(row["id"], None)
        if opened is None:
            return
        number, began = opened
        self._edge("task.complete", row, number, batch, status="succeeded" if succeeded else "skipped",
                   duration_ms=int((time.monotonic() - began) * 1000), error=None)

    def _edge(self, kind, row, number, batch, **fields):
        edge = (number, row["id"], kind)
        if kind == "task.complete":
            start = (number, row["id"], "task.start")
            if (start not in self.written_edges and not any(key == start for key, _ in batch)
                    and not any(key == start for key, _ in self.pending_edges)):
                # An unconfirmed start must not result in an orphan close.
                return
        if edge not in self.written_edges:
            payload = dict(task_id="todo:" + row["id"], task_content=row["content"],
                           source="todo", timestamp=time.time(), **fields)
            batch.append((edge, OutputSchema(type=kind, index=0, payload=payload)))

    def _open_work(self, batch):
        for index, row in enumerate(self.rows):
            if row["status"] == "in_progress":
                self._start(row, index, batch)

    async def _write(self, session, batch, *, update=False):
        if not self.owns(session) or self.plan_id is None:
            return
        # Keep the original edge order and timestamps, but only ever send the latest list.
        batch = self.pending_edges + batch
        if update:
            self.dirty = True
            batch.append((None, OutputSchema(type="task.update", index=0,
                                             payload=task_update(self.rows, self.plan_id, self.revision))))
        if not batch:
            return
        written = 0
        try:
            result = await self.publish(session, tuple(frame for _, frame in batch),
                                        request_id=self.request_id, plan_id=self.plan_id,
                                        revision=self.revision)
            written, _ = result
            self.pending_edges = self._retryable_edges(batch[written:], isinstance(result, UncertainTaskWrite))
        except asyncio.CancelledError as exc:
            self.pending_edges.clear()
            written = getattr(exc, "written_task_frames", 0)
            raise
        finally:
            for edge, _ in batch[:written]:
                if edge is None:
                    self.written_revision = self.revision
                    self.dirty = False
                else:
                    self.written_edges.add(edge)
            if written < len(batch):
                self.dirty = True

    @staticmethod
    def _retryable_edges(remaining, uncertain):
        # A timeout can interrupt the writer after enqueue. Do not duplicate that
        # edge or replay its paired close without a confirmed start.
        if uncertain and remaining:
            unknown, _ = remaining[0]
            remaining = remaining[1:]
            if unknown and unknown[2] == "task.start":
                close = (unknown[0], unknown[1], "task.complete")
                remaining = [(key, frame) for key, frame in remaining if key != close]
        return [(edge, frame) for edge, frame in remaining if edge is not None]

    async def work(self, session, iteration):
        async with self.lock:
            if not self.owns(session):
                return
            self.work_iteration = iteration
            if not self.reliable:
                return
            if not self.dirty and (self.opened or not self.rows):
                return
            batch = []
            self._open_work(batch)
            await self._write(session, batch, update=self.dirty)

    async def close_segments(self, session):
        async with self.lock:
            if self.owns(session):
                batch = []
                for row in self.rows:
                    self._finish(row, batch)
                await self._write(session, batch)

    async def accept(self, session, snapshot, *, origin, on_accept, recover, iteration=0):
        async with self.lock:
            if not self.owns(session):
                return False
            if snapshot is None:
                if origin != "restore":
                    self.reliable = False
                    return False
                snapshot = await recover()
                if snapshot is None or not self.owns(session):
                    self.reliable = False
                    return False
            rows = execution_rows(snapshot, self.generation)
            plan, version = snapshot.plan_id, snapshot.revision
            if rows is None or not plan:
                self.reliable = False
                return False
            if plan in self.retired:
                return False
            if not rows and snapshot.todos:
                # 仅含旧代或个人提醒的文件不能占用本轮计划，也不能清空被替换的计划。
                if not self.rows or origin == "create":
                    return False
            changed_plan = self.plan_id is not None and plan != self.plan_id
            if changed_plan and origin not in ("create", "restore"):
                return False
            if not changed_plan and version < self.revision:
                return False
            if not snapshot.versioned and self.plan_id and self.plan_id != "legacy":
                return False
            if not changed_plan and version == self.revision:
                if rows == self.rows:
                    if self.reliable and (self.dirty or origin == "restore"):
                        await self._write(session, [], update=True)
                    return False
                if snapshot.versioned:
                    logger.warning("Conflicting Flash task revision plan=%s revision=%s", plan, version)
                    current = await recover()
                    if not self.owns(session) or current is None:
                        self.reliable = False
                        return False
                    if current.plan_id != plan or current.revision < version:
                        self.reliable = False
                        return False
                    rows = execution_rows(current, self.generation)
                    if rows is None:
                        self.reliable = False
                        return False
                    if current.revision == version:
                        # One revision must never be published twice with different content.
                        self.reliable = rows == self.rows
                        if not self.reliable:
                            self.dirty = True
                        return False
                    snapshot = current
                    version = current.revision
            batch = []
            before = {row["id"]: row for row in self.rows}
            if changed_plan:
                self.retired.add(self.plan_id)
                # A retired plan must never open a segment on its replacement. Still close
                # starts that actually reached the session before the replacement.
                self.pending_edges = [
                    (edge, frame) for edge, frame in self.pending_edges
                    if edge[2] == "task.complete" and (edge[0], edge[1], "task.start") in self.written_edges
                ]
                for row in self.rows:
                    self._finish(row, batch)
                before.clear()
                self.touched.clear()
                self.written_revision = -1
            first = self.plan_id is None or changed_plan
            self.rows, self.plan_id, self.revision = rows, plan, version
            self.reliable = True
            current = {row["id"]: row for row in rows}
            if origin == "restore":
                self.touched.update(row["id"] for row in rows if row["status"] in ("pending", "in_progress"))
            else:
                self.touched.update(key for key, row in current.items() if before.get(key) != row)
            on_accept(rows, snapshot, origin)
            self._sync_perf()
            self._transitions(batch, before, current, first, origin)
            await self._write(session, batch, update=True)
            if first and self.work_iteration == iteration and not self.dirty:
                batch = []
                self._open_work(batch)
                await self._write(session, batch)
            return True

    def _transitions(self, batch, before, current, first, origin) -> None:
        rows = self.rows
        # Close known segments first, even if the next active row comes earlier.
        previously_open = set(self.opened)
        for key, row in before.items():
            after = current.get(key)
            if not after or after["status"] != "in_progress":
                self._finish(after or row, batch, bool(after and after["status"] == "completed"))
        if not first and origin != "restore":
            for index, row in enumerate(rows):
                key = row["id"]
                if (key not in previously_open and row["status"] in ("completed", "cancelled")
                        and before.get(key, {}).get("status") in ("pending", "in_progress")):
                    self._start(row, index, batch)
                    self._finish(row, batch, row["status"] == "completed")
            for index, row in enumerate(rows):
                if (row["status"] == "in_progress"
                        and before.get(row["id"], {}).get("status") != "in_progress"):
                    self._start(row, index, batch)

    def _sync_perf(self):
        from jiuwenswarm.perf.guard import run_perf_safe
        from jiuwenswarm.perf.todo_tracker import sync_main_agent_todos, todos_from_items

        run_perf_safe("FlashTodoRail", "sync committed tasks",
                      lambda: sync_main_agent_todos(todos_from_items(self.rows), session_id=self.session_id))
