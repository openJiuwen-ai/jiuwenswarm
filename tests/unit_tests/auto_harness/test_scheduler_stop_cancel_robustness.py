# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Scheduler stop/cancel paths must tolerate exec tasks that die with an exception.

基线缺陷：``_execute_scheduled_task`` 的 finally 里做 task store 持久化
（add_execution_record / update_task）。这些写入抛异常时，exec task 以
RuntimeError 结尾而非 CancelledError；``stop()`` / ``cancel_execution()``
的 ``await exec_task`` 只捕 ``asyncio.CancelledError``，异常直接传播——
``stop()`` 中断后续清理（``_running_executions.clear()`` 与 loop 取消全部
跳过），``cancel_execution()`` 中 ``_running_executions.pop`` 被跳过，
task_id 永久卡死，``trigger_immediate`` 与调度循环从此拒绝该任务。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.auto_harness.scheduler import Scheduler

pytestmark = pytest.mark.asyncio


class _BrokenExecRunner:
    """Exec task：被取消后在收尾阶段抛 RuntimeError（模拟 store 写入失败）。

    必须真正进入 try 块并挂起后再被取消——对尚未启动的任务 cancel() 会在
    协程体外抛 CancelledError，打不中"收尾阶段抛异常"的缺陷形态。
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def __call__(self) -> None:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise RuntimeError("task store write failed in finally")


class _FakeStore:
    def __init__(self) -> None:
        self.records: list[dict] = []
        self.updates: list[tuple[str, dict]] = []
        self.fail_record = False

    def get_task(self, task_id: str) -> dict | None:
        if task_id != "task-1":
            return None
        return {
            "task_id": task_id,
            "query": "hi",
            "interval_hours": 1,
            "status": "pending",
            "current_execution_id": "exec-1",
            "execution_history": [
                {
                    "execution_id": "exec-1",
                    "started_at": "2026-01-01T00:00:00+00:00",
                    "log_path": "log.txt",
                },
            ],
        }

    def get_log_path(self, task_id: str, execution_id: str) -> Path:
        return Path("log.txt")

    async def add_execution_record(self, task_id: str, record: dict) -> None:
        if self.fail_record:
            raise RuntimeError("store write failed")
        self.records.append(record)

    async def update_task(self, task_id: str, patch: dict) -> None:
        self.updates.append((task_id, patch))


class _NoopService:
    """run() 立即结束的空服务，让 _execute_scheduled_task 走到收尾段。"""

    _agent = None

    async def run(self, *args, **kwargs):
        if False:
            yield None


async def test_stop_tolerates_exec_task_exception_and_still_clears_state() -> None:
    scheduler = Scheduler(service=SimpleNamespace(), task_store=SimpleNamespace())
    runner = _BrokenExecRunner()
    exec_task = asyncio.create_task(runner())
    await runner.started.wait()
    scheduler._running_executions["task-1"] = exec_task

    # 修复前：RuntimeError 直接传播，clear() 与 loop 取消被跳过
    await scheduler.stop()

    assert scheduler._running_executions == {}
    assert scheduler._loop_task is None


async def test_cancel_execution_tolerates_exec_task_exception() -> None:
    store = _FakeStore()
    scheduler = Scheduler(
        service=SimpleNamespace(cancel_session_run=lambda _session_id: None),
        task_store=store,
    )
    runner = _BrokenExecRunner()
    exec_task = asyncio.create_task(runner())
    await runner.started.wait()
    scheduler._running_executions["task-1"] = exec_task

    # 修复前：RuntimeError 传播，pop 与执行历史记录被跳过
    assert await scheduler.cancel_execution("task-1") is True

    assert "task-1" not in scheduler._running_executions
    assert store.records and store.records[0]["status"] == "cancelled"
    assert ("task-1", {"status": "cancelled", "current_execution_id": None}) in store.updates


async def test_teardown_store_failure_still_resets_task_status() -> None:
    """收尾持久化失败互不拖累：add_execution_record 抛异常时状态复位仍执行。

    基线缺陷（检视补充）：``_execute_scheduled_task`` 收尾 finally 里
    ``add_execution_record`` 抛异常会跳过后续 ``update_task``——磁盘任务残留
    ``running``，``trigger_immediate`` 的 status gate 与调度循环的 pending
    过滤继续拒绝该任务，重启后 reconcile 对无终态事件的 running 任务也不
    复位，任务永久不可再调度。
    """
    store = _FakeStore()
    store.fail_record = True
    scheduler = Scheduler(service=_NoopService(), task_store=store)

    assert await scheduler.trigger_immediate("task-1") is True
    exec_task = scheduler._running_executions["task-1"]
    # 修复前：add_execution_record 的异常从收尾逸出，exec task 以 RuntimeError 结束
    await asyncio.wait_for(exec_task, timeout=30.0)

    assert "task-1" not in scheduler._running_executions
    resets = [
        patch for tid, patch in store.updates
        if tid == "task-1" and patch.get("status") == "pending"
    ]
    assert resets, (
        "add_execution_record 失败不得拖累状态复位（磁盘残留 running 会让任务永久不可再调度）"
    )


async def test_unexpected_execution_failure_releases_the_task_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """执行自发失败（非取消路径）也必须释放 _running_executions 条目。

    `_run_scheduled_task` 收尾必须自清理：否则条目泄漏后 trigger_immediate
    与调度循环永远拒绝该任务（"already running"），进程存活期内无法恢复。
    """
    store = _FakeStore()
    scheduler = Scheduler(service=SimpleNamespace(), task_store=store)

    async def broken_execute(task: dict) -> None:
        raise RuntimeError("task store write failed")

    monkeypatch.setattr(scheduler, "_execute_scheduled_task", broken_execute)

    assert await scheduler.trigger_immediate("task-1") is True
    exec_task = scheduler._running_executions["task-1"]
    with pytest.raises(RuntimeError):
        await exec_task

    assert "task-1" not in scheduler._running_executions


class _CountingStore(_FakeStore):
    """``update_task`` 真实合并到任务记录，用于验证连续失败计数持久化。"""

    def __init__(self) -> None:
        super().__init__()
        self.task: dict = {
            "task_id": "task-1",
            "query": "hi",
            "interval_hours": 1,
            "status": "pending",
            "next_run_time": "2026-01-01T00:00:00+00:00",
            "current_execution_id": None,
            "execution_history": [],
        }

    def get_task(self, task_id: str) -> dict | None:
        if task_id != "task-1":
            return None
        return self.task

    async def update_task(self, task_id: str, patch: dict) -> None:
        self.updates.append((task_id, patch))
        if task_id == "task-1":
            self.task.update(patch)


async def test_consecutive_unexpected_failures_mark_task_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连续意外失败达上限：任务转 failed 并保留错误，不再被无限重试。

    基线缺陷（检视补充）：意外失败后无条件复位 pending，而一次性任务的
    ``next_run_time`` 停留在创建时刻（早已到期，``update_task`` 是合并语义
    不会清除它），``list_pending_tasks`` 每 60 秒都会重新捞起同一任务——
    失败可稳定复现（store 持续写失败、模型持续报错）时就是无退避、无上限
    的紧重试循环，持续占用执行槽位。修复后连续失败计数持久化到任务，达到
    上限转 ``failed`` 终态并保留 ``last_error``。
    """
    store = _CountingStore()
    scheduler = Scheduler(service=SimpleNamespace(), task_store=store)

    async def broken_execute(task: dict) -> None:
        raise RuntimeError("persistent scheduler failure")

    monkeypatch.setattr(scheduler, "_execute_scheduled_task", broken_execute)

    for expected_failures in (1, 2):
        with pytest.raises(RuntimeError):
            await scheduler._run_scheduled_task({"task_id": "task-1", "query": "hi"})
        assert store.task["status"] == "pending", (
            "未达上限前保持 pending，保留既有的重试语义"
        )
        assert store.task["consecutive_failures"] == expected_failures

    with pytest.raises(RuntimeError):
        await scheduler._run_scheduled_task({"task_id": "task-1", "query": "hi"})

    assert store.task["status"] == "failed"
    assert store.task["consecutive_failures"] == 3
    assert "persistent scheduler failure" in store.task["last_error"]
    # failed 终态后调度循环与 trigger_immediate 都不再捞起该任务
    assert await scheduler.trigger_immediate("task-1") is False
