# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Worker 侧 run keepalive:run 存活期主动续租会话(B_20261219_1800)与租户池 Manager 续约(B_20261221_2120)。

保护目标 = 工作流控制器的存活句柄会话(_active ∪ _paused):执行、审批
挂起(park,时长不限)均受保护;工作流收尾(句柄注销)立即停止保护,Pod 照
常回收。持久流的流任务/运行时注册表不参与判定(persistent stream 按设
计跨消息存活,会话级信号会把工作流结束后的 Pod 永久钉住)。
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
import pytest_asyncio
from types import SimpleNamespace

import jiuwenswarm.agents.harness.team.team_manager as team_manager_module
from jiuwenswarm.extensions.runtime_management_extension import run_keepalive


class _FakeTouchClient:
    def __init__(self, *, results: list[bool | Exception] | None = None) -> None:
        self.touch_calls: list[tuple[str, str]] = []
        self._results = list(results or [])

    async def touch(self, *, session_id: str, request_id: str) -> bool:
        self.touch_calls.append((session_id, request_id))
        if self._results:
            result = self._results.pop(0)
            if isinstance(result, Exception):
                raise result
            return bool(result)
        return True


class _FakeTenantPool:
    def __init__(self) -> None:
        self.touch_calls: list[set[str]] = []

    async def touch_managers_hosting_team_runs(self, live_sessions: set[str]) -> int:
        self.touch_calls.append(set(live_sessions))
        return len(live_sessions)


def _set_workflow_sessions(monkeypatch, sessions: set[str]) -> None:
    """Patch the workflow handle probe; the keepalive loop re-imports it per tick."""
    monkeypatch.setattr(
        team_manager_module,
        "workflow_session_ids",
        lambda: set(sessions),
    )


def _inject_client(monkeypatch, client: _FakeTouchClient | None) -> None:
    monkeypatch.setattr(run_keepalive, "_build_touch_client", lambda: client)


def _inject_tenant_pool(monkeypatch, pool: _FakeTenantPool | None) -> None:
    """Patch the pool probe; the keepalive loop imports the class per tick."""
    from jiuwenswarm.enterprise.tenant.tenant_agent_pool import TenantAgentPool

    monkeypatch.setattr(
        TenantAgentPool,
        "peek_instance",
        classmethod(lambda cls: pool),
    )


async def _wait_for(predicate, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)


@pytest_asyncio.fixture(autouse=True)
async def _isolate_state(monkeypatch):
    """Reset module singletons and keep every test endpoint-free by default."""
    monkeypatch.delenv("GATEWAY_RUNTIME_MANAGER_URL", raising=False)
    monkeypatch.delenv(run_keepalive._ENABLED_ENV, raising=False)
    monkeypatch.delenv(run_keepalive._INTERVAL_ENV, raising=False)
    run_keepalive.reset_run_keepalive_state_for_tests()
    yield
    task = run_keepalive._task
    run_keepalive.reset_run_keepalive_state_for_tests()
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(BaseException):
            await task


@pytest.mark.asyncio
async def test_ensure_touches_active_sessions_and_is_idempotent(monkeypatch) -> None:
    """活跃 run 的会话被周期性 touch,request_id 逐次更新。"""
    client = _FakeTouchClient()
    _inject_client(monkeypatch, client)
    _set_workflow_sessions(monkeypatch, {"sess-run-1"})
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.05)

    run_keepalive.ensure_run_keepalive()
    first_task = run_keepalive._task
    assert first_task is not None

    await _wait_for(lambda: len(client.touch_calls) >= 2)
    run_keepalive.ensure_run_keepalive()
    assert run_keepalive._task is first_task
    assert {session for session, _ in client.touch_calls} == {"sess-run-1"}
    assert all(request_id for _, request_id in client.touch_calls)
    assert len({request_id for _, request_id in client.touch_calls}) > 1


@pytest.mark.asyncio
async def test_touch_stops_once_the_run_finishes(monkeypatch) -> None:
    """run 收口(句柄注销)后该会话不再被 touch——Pod 可回收(幽灵修复核心)。"""
    client = _FakeTouchClient()
    _inject_client(monkeypatch, client)
    _set_workflow_sessions(monkeypatch, {"sess-run-1"})
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.05)

    run_keepalive.ensure_run_keepalive()
    await _wait_for(lambda: len(client.touch_calls) >= 2)

    # 工作流收尾:句柄从 _active/_paused 注销,存活集清空
    _set_workflow_sessions(monkeypatch, set())
    await asyncio.sleep(0.15)
    count_after_finish = len(client.touch_calls)
    await asyncio.sleep(0.15)
    assert len(client.touch_calls) == count_after_finish


@pytest.mark.asyncio
async def test_touch_miss_and_transport_error_keep_the_loop_running(monkeypatch) -> None:
    """touch False / 传输异常只记日志,循环持续到 run 收口,不爆发重试。"""
    client = _FakeTouchClient(
        results=[False, RuntimeError("transport down"), True]
    )
    _inject_client(monkeypatch, client)
    _set_workflow_sessions(monkeypatch, {"sess-run-1"})
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.05)

    run_keepalive.ensure_run_keepalive()
    await _wait_for(lambda: len(client.touch_calls) >= 3)

    task = run_keepalive._task
    assert task is not None and not task.done()
    assert [session for session, _ in client.touch_calls] == ["sess-run-1"] * 3


@pytest.mark.asyncio
async def test_idle_loop_stops_then_restarts_on_demand(monkeypatch) -> None:
    """连续空闲达到阈值后循环自停;下次注册按需重启。"""
    client = _FakeTouchClient()
    _inject_client(monkeypatch, client)
    _set_workflow_sessions(monkeypatch, set())
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.02)
    monkeypatch.setattr(run_keepalive, "_IDLE_TICKS_BEFORE_STOP", 2)

    run_keepalive.ensure_run_keepalive()
    task = run_keepalive._task
    assert task is not None
    await _wait_for(task.done)
    assert run_keepalive._task is task

    _set_workflow_sessions(monkeypatch, {"sess-run-2"})
    run_keepalive.ensure_run_keepalive()
    restarted = run_keepalive._task
    assert restarted is not None and restarted is not task
    await _wait_for(lambda: bool(client.touch_calls))


@pytest.mark.asyncio
async def test_disabled_env_blocks_start(monkeypatch) -> None:
    """开关关闭时不启动循环。"""
    client = _FakeTouchClient()
    _inject_client(monkeypatch, client)
    _set_workflow_sessions(monkeypatch, {"sess-run-1"})
    monkeypatch.setenv(run_keepalive._ENABLED_ENV, "0")

    run_keepalive.ensure_run_keepalive()

    assert run_keepalive._task is None
    assert client.touch_calls == []


@pytest.mark.asyncio
async def test_missing_endpoint_starts_loop_with_manager_touch_only(monkeypatch) -> None:
    """endpoint 不可解析时循环仍启动:租约 touch 关闭,manager touch 照常（缺陷 B）。"""
    fake_pool = _FakeTenantPool()
    _inject_tenant_pool(monkeypatch, fake_pool)
    _inject_client(monkeypatch, None)
    _set_workflow_sessions(monkeypatch, {"sess-run-1"})
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.05)

    run_keepalive.ensure_run_keepalive()
    task = run_keepalive._task
    assert task is not None

    await _wait_for(lambda: len(fake_pool.touch_calls) >= 2)
    assert run_keepalive._task is task


@pytest.mark.asyncio
async def test_manager_touch_runs_alongside_lease_touch(monkeypatch) -> None:
    """租约 touch 与 manager touch 在同一扫描循环内并行工作。"""
    fake_pool = _FakeTenantPool()
    _inject_tenant_pool(monkeypatch, fake_pool)
    client = _FakeTouchClient()
    _inject_client(monkeypatch, client)
    _set_workflow_sessions(monkeypatch, {"sess-run-1"})
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.05)

    run_keepalive.ensure_run_keepalive()
    await _wait_for(
        lambda: len(fake_pool.touch_calls) >= 1 and len(client.touch_calls) >= 1
    )
    assert len(fake_pool.touch_calls) >= 1
    # targets 只含工作流句柄的存活会话
    assert all(calls == {"sess-run-1"} for calls in fake_pool.touch_calls)


@pytest.mark.asyncio
async def test_manager_touch_skipped_when_idle(monkeypatch) -> None:
    """无活跃 run 时空转 tick 不触碰租户池,空闲阈值后循环自停。"""
    fake_pool = _FakeTenantPool()
    _inject_tenant_pool(monkeypatch, fake_pool)
    _inject_client(monkeypatch, None)
    _set_workflow_sessions(monkeypatch, set())
    monkeypatch.setattr(run_keepalive, "_interval_seconds", lambda: 0.02)
    monkeypatch.setattr(run_keepalive, "_IDLE_TICKS_BEFORE_STOP", 2)

    run_keepalive.ensure_run_keepalive()
    task = run_keepalive._task
    assert task is not None
    await _wait_for(task.done)
    assert fake_pool.touch_calls == []


@pytest.mark.asyncio
async def test_team_manager_aggregation_spans_stream_task_and_active_runtime(
    monkeypatch,
) -> None:
    """单例聚合查询覆盖 stream task 与 active runtime 两张注册表。"""
    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()
    monkeypatch.setattr(team_manager_module, "_team_manager", manager)

    async def _idle() -> None:
        await asyncio.sleep(3600)

    task = asyncio.create_task(_idle())
    try:
        manager.register_stream_task("sess-stream", task)
        manager.commit_runtime_ready("sess-active", "design-team")

        assert manager.active_runtime_session_ids() == {"sess-stream", "sess-active"}
        assert team_manager_module.active_team_runtime_session_ids() == {
            "sess-stream",
            "sess-active",
        }
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_workflow_session_ids_spans_active_and_paused_handles(monkeypatch) -> None:
    """工作流存活集覆盖 _active 与 _paused 两个句柄登记簿(审批挂起受保护)。"""
    from types import SimpleNamespace

    from jiuwenswarm.agents.harness.team.team_manager import TeamManager

    manager = TeamManager()

    class _FakeController:
        """模拟 agent-core 控制器:探针方法由 patch 注入到真实类,fake 自带同签名。"""

        def __init__(self) -> None:
            self._active = {
                "wf-1": SimpleNamespace(session_id="sess-active"),
            }
            self._paused = {
                "wf-2": SimpleNamespace(session_id="sess-parked"),
            }

        def live_run_session_ids(self) -> set[str]:
            sessions = set()
            for registry in (self._active, self._paused):
                for handle in registry.values():
                    sessions.add(handle.session_id)
            return sessions

    manager._background_task_controllers["ctl"] = _FakeController()
    assert manager.workflow_session_ids() == {"sess-active", "sess-parked"}


@pytest.mark.asyncio
async def test_workflow_probe_patch_reads_active_and_paused(monkeypatch) -> None:
    """探针 patch 在真实控制器类上注入 live_run_session_ids,读取两类句柄簿。"""
    from openjiuwen.agent_teams.runtime.background_task_controller import (
        BackgroundTaskController,
    )

    from jiuwenswarm.agents.harness.team import team_manager as tm_module

    monkeypatch.setattr(tm_module, "_RUN_PROBE_PATCHED", False)
    tm_module._apply_workflow_run_probe_patch()

    controller = BackgroundTaskController()
    controller._active = {"wf-1": SimpleNamespace(session_id="sess-a")}
    controller._paused = {"wf-2": SimpleNamespace(session_id="sess-b")}

    assert controller.live_run_session_ids() == {"sess-a", "sess-b"}


@pytest.mark.asyncio
async def test_module_probe_never_creates_the_singleton(monkeypatch) -> None:
    """模块级探测在单例未创建时返回空集,不触发单例构造。"""
    monkeypatch.setattr(team_manager_module, "_team_manager", None)
    assert team_manager_module.active_team_runtime_session_ids() == set()
    assert team_manager_module.workflow_session_ids() == set()
    assert team_manager_module._team_manager is None
