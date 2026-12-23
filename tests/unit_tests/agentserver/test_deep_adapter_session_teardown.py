# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest

from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
    RootPermissionQueue,
)
from jiuwenswarm.server.runtime.agent_adapter import interface_deep as interface_deep_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
    _session_adapter_idle_ttl_default,
)
from jiuwenswarm.server.runtime.agent_adapter.permission_runtime_state import (
    SessionPermissionState,
)


def _make_adapter(**state: object) -> JiuWenSwarmDeepAdapter:
    """Create a bare adapter with internal state set via setattr."""
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    for name, value in state.items():
        setattr(adapter, name, value)
    return adapter


class _IdleChildAdapter:
    def __init__(self) -> None:
        self.cleaned = False
        self._permission_state = SessionPermissionState()
        self._root_permission_queue = RootPermissionQueue()

    @staticmethod
    def is_session_active(_session_id: str) -> bool:
        return False

    @staticmethod
    def is_deep_agent_executing_for_session(_session_id: str) -> bool:
        return False

    def _has_live_root_permission_owner(self, session_id: str) -> bool:
        return self._root_permission_queue.has_live(root_session_id=session_id)

    async def cleanup(self) -> None:
        self.cleaned = True


class _BlockingCleanupChildAdapter(_IdleChildAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.cleanup_started = asyncio.Event()
        self.cleanup_can_finish = asyncio.Event()

    async def cleanup(self) -> None:
        self.cleanup_started.set()
        await self.cleanup_can_finish.wait()
        await super().cleanup()


class _EvolutionRail:
    def __init__(self) -> None:
        self.cleaned = False

    async def cleanup_background_tasks(self) -> None:
        self.cleaned = True


class _FailingEvolutionRail:
    async def cleanup_background_tasks(self) -> None:
        raise RuntimeError("background evolution remains active")


def test_idle_ttl_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_IDLE_TTL_SEC", "60")
    assert _session_adapter_idle_ttl_default() == 60


def test_idle_ttl_env_invalid_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in ("abc", "-1", "0", "   "):
        monkeypatch.setenv("JIUWENSWARM_SESSION_ADAPTER_IDLE_TTL_SEC", bad)
        assert _session_adapter_idle_ttl_default() == 2 * 60 * 60


def test_idle_ttl_env_absent_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_SESSION_ADAPTER_IDLE_TTL_SEC", raising=False)
    assert _session_adapter_idle_ttl_default() == 2 * 60 * 60


def test_other_active_sessions_treats_subagent_as_related() -> None:
    adapter = _make_adapter(
        _active_session_ids={
            "tui_main": 1,
            "tui_main_sub_explore": 1,
        },
    )

    assert getattr(adapter, "_other_active_sessions")("tui_main") == 0
    assert getattr(adapter, "_other_active_sessions")("tui_main_sub_explore") == 0


@pytest.mark.asyncio
async def test_adapter_cleanup_drains_detached_evolution_tasks() -> None:
    rail = _EvolutionRail()
    adapter = _make_adapter(_skill_evolution_rail=rail)

    await getattr(adapter, "_cleanup_evolution_background_tasks")()

    assert rail.cleaned is True


@pytest.mark.asyncio
async def test_adapter_cleanup_drains_ttse_with_host_timeout(monkeypatch) -> None:
    class _BgTask:
        def __init__(self) -> None:
            self.cancelled = False
            self._done = False

        def done(self) -> bool:
            return self._done

        async def wait(self) -> None:
            await asyncio.sleep(3600)

        async def cancel(self, reason: str | None = None) -> None:
            del reason
            self.cancelled = True
            self._done = True

    slow = _BgTask()
    rail = SimpleNamespace(_bg_tasks={slow})
    adapter = _make_adapter(_skill_evolution_rail=None, _ttse_rail=rail)
    monkeypatch.setattr(interface_deep_module, "_TTSE_CLEANUP_WAIT_SECS", 0.01)

    await getattr(adapter, "_cleanup_evolution_background_tasks")()

    assert slow.cancelled is True
    assert rail._bg_tasks == set()


@pytest.mark.asyncio
async def test_adapter_cleanup_propagates_evolution_cleanup_failure() -> None:
    adapter = _make_adapter(_skill_evolution_rail=_FailingEvolutionRail())

    with pytest.raises(RuntimeError, match="background evolution remains active"):
        await getattr(adapter, "_cleanup_evolution_background_tasks")()


def test_other_active_sessions_counts_unrelated_sessions() -> None:
    adapter = _make_adapter(
        _active_session_ids={
            "tui_a": 1,
            "tui_b": 1,
        },
    )

    assert getattr(adapter, "_other_active_sessions")("tui_a") == 1


@pytest.mark.asyncio
async def test_cancel_session_agent_tasks_cancels_registered_task() -> None:
    adapter = _make_adapter(_session_agent_tasks={})
    cancelled = asyncio.Event()

    async def worker() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.create_task(worker())
    getattr(adapter, "_session_agent_tasks")["sess_x"] = {task}
    await asyncio.sleep(0)

    cancelled_count = await getattr(adapter, "_cancel_session_agent_tasks")("sess_x")
    assert cancelled_count == 1
    await asyncio.wait_for(cancelled.wait(), timeout=2)


def test_is_session_live_when_deep_agent_stream_task_running() -> None:
    from unittest.mock import MagicMock

    instance = MagicMock()
    setattr(instance, "_invoke_active", True)
    stream_task = MagicMock()
    stream_task.done.return_value = False
    setattr(instance, "_stream_process_task", stream_task)
    loop_session = MagicMock()
    loop_session.get_session_id.return_value = "tui_main"
    setattr(instance, "_loop_session", loop_session)
    adapter = _make_adapter(
        _active_session_ids={},
        _session_agent_tasks={},
        _instance=instance,
    )

    assert getattr(adapter, "_is_session_live")("tui_main") is True
    assert getattr(adapter, "_other_active_sessions")("tui_other") == 1


@pytest.mark.asyncio
async def test_cleanup_session_adapter_removes_idle_child_adapter() -> None:
    child = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_exit": child},
        _session_adapter_locks={"sess_exit": asyncio.Lock()},
        _session_adapter_last_used={"sess_exit": 1.0},
        _session_adapter_versions={"sess_exit": 1},
        _session_adapter_reload_failures={"sess_exit": (1, 1.0)},
    )

    removed = await getattr(parent, "cleanup_session_adapter")("sess_exit")

    assert removed is True
    assert child.cleaned is True
    assert getattr(parent, "_session_adapters") == {}
    assert getattr(parent, "_session_adapter_locks") == {}
    assert getattr(parent, "_session_adapter_last_used") == {}
    assert getattr(parent, "_session_adapter_versions") == {}
    assert getattr(parent, "_session_adapter_reload_failures") == {}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_keeps_session_with_active_team_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B_20261219_1800：审批挂起期 run 无 adapter 侧活跃计数，淘汰必须看 team_manager。"""
    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    child = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess-human": child},
        _session_adapter_locks={"sess-human": asyncio.Lock()},
        _session_adapter_last_used={"sess-human": 1.0},
        _session_adapter_versions={"sess-human": 1},
        _session_adapter_reload_failures={},
    )
    monkeypatch.setattr(
        team_manager_module,
        "active_team_runtime_session_ids",
        lambda: {"sess-human"},
    )

    removed = await parent.cleanup_session_adapter("sess-human")

    assert removed is False
    assert child.cleaned is False
    assert parent._session_adapters == {"sess-human": child}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_evicts_when_team_run_finished(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run 已收口（不在活跃集合）时，空闲淘汰行为不变。"""
    import jiuwenswarm.agents.harness.team.team_manager as team_manager_module

    child = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess-done": child},
        _session_adapter_locks={"sess-done": asyncio.Lock()},
        _session_adapter_last_used={"sess-done": 1.0},
        _session_adapter_versions={"sess-done": 1},
        _session_adapter_reload_failures={},
    )
    monkeypatch.setattr(
        team_manager_module,
        "active_team_runtime_session_ids",
        lambda: {"sess-other"},
    )

    removed = await parent.cleanup_session_adapter("sess-done")

    assert removed is True
    assert child.cleaned is True
    assert parent._session_adapters == {}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_keeps_pending_permission_owner() -> None:
    child = _IdleChildAdapter()
    card = child._root_permission_queue.begin(
        root_session_id="sess-pending",
        request_id="request-old",
        execution_session_id="sess-pending",
        tool_call_id="call-old",
        tool_name="bash",
    )
    child._root_permission_queue.mark_pending(
        card.key,
        request=InterruptRequest(
            message="approve",
            metadata={"tool_invocation_key": card.key.to_wire()},
        ),
        auto_manual=True,
        root_context=None,
    )
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess-pending": child},
        _session_adapter_locks={"sess-pending": asyncio.Lock()},
        _session_adapter_last_used={"sess-pending": 1.0},
        _session_adapter_versions={"sess-pending": 1},
        _session_adapter_reload_failures={},
    )

    removed = await parent.cleanup_session_adapter("sess-pending")

    assert removed is False
    assert child.cleaned is False
    assert parent._session_adapters == {"sess-pending": child}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_without_child_keeps_runtime_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    runtime_state_path = tmp_path / "sess_missing.yaml"
    runtime_state_path.write_text("mode: agent.plan\n", encoding="utf-8")
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_adapter.interface_deep.get_runtime_state_path",
        lambda _session_id: runtime_state_path,
    )
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={},
        _session_adapter_locks={"sess_missing": asyncio.Lock()},
        _session_adapter_last_used={"sess_missing": 1.0},
        _session_adapter_versions={"sess_missing": 1},
        _session_adapter_reload_failures={"sess_missing": (1, 1.0)},
    )

    removed = await getattr(parent, "cleanup_session_adapter")("sess_missing")

    assert removed is False
    assert runtime_state_path.exists()
    assert getattr(parent, "_session_adapter_locks") == {}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_defers_inflight_child_creation() -> None:
    lock = asyncio.Lock()
    await lock.acquire()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={},
        _session_adapter_locks={"sess_race": lock},
        _session_adapter_last_used={"sess_race": 1.0},
        _session_adapter_versions={"sess_race": 1},
        _session_adapter_reload_failures={},
    )

    cleanup_task = asyncio.create_task(
        getattr(parent, "cleanup_session_adapter")("sess_race")
    )
    await asyncio.sleep(0)
    assert cleanup_task.done() is False

    child = _IdleChildAdapter()
    getattr(parent, "_session_adapters")["sess_race"] = child
    lock.release()

    removed = await asyncio.wait_for(cleanup_task, timeout=2)

    assert removed is False
    assert child.cleaned is False
    assert getattr(parent, "_session_adapters") == {"sess_race": child}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_defers_locked_cached_child_adapter() -> None:
    lock = asyncio.Lock()
    await lock.acquire()
    child = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_locked": child},
        _session_adapter_locks={"sess_locked": lock},
        _session_adapter_last_used={"sess_locked": 1.0},
        _session_adapter_versions={"sess_locked": 1},
        _session_adapter_reload_failures={},
    )

    cleanup_task = asyncio.create_task(
        getattr(parent, "cleanup_session_adapter")("sess_locked")
    )
    await asyncio.sleep(0)

    assert cleanup_task.done() is False
    assert child.cleaned is False

    lock.release()
    removed = await asyncio.wait_for(cleanup_task, timeout=2)

    assert removed is False
    assert child.cleaned is False
    assert getattr(parent, "_session_adapters") == {"sess_locked": child}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_prunes_lock_after_failed_inflight_creation() -> None:
    lock = asyncio.Lock()
    await lock.acquire()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={},
        _session_adapter_locks={"sess_failed_create": lock},
        _session_adapter_last_used={"sess_failed_create": 1.0},
        _session_adapter_versions={"sess_failed_create": 1},
        _session_adapter_reload_failures={},
    )

    cleanup_task = asyncio.create_task(
        getattr(parent, "cleanup_session_adapter")("sess_failed_create")
    )
    await asyncio.sleep(0)
    assert cleanup_task.done() is False

    lock.release()
    removed = await asyncio.wait_for(cleanup_task, timeout=2)

    assert removed is False
    assert getattr(parent, "_session_adapter_locks") == {}
    assert getattr(parent, "_session_adapter_last_used") == {}
    assert getattr(parent, "_session_adapter_versions") == {}


@pytest.mark.asyncio
async def test_concurrent_cleanup_prunes_empty_session_lock() -> None:
    lock = asyncio.Lock()
    child = _BlockingCleanupChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_concurrent_cleanup": child},
        _session_adapter_locks={"sess_concurrent_cleanup": lock},
        _session_adapter_last_used={"sess_concurrent_cleanup": 1.0},
        _session_adapter_versions={"sess_concurrent_cleanup": 1},
        _session_adapter_reload_failures={
            "sess_concurrent_cleanup": (1, 1.0),
        },
    )

    first = asyncio.create_task(
        getattr(parent, "cleanup_session_adapter")("sess_concurrent_cleanup")
    )
    await asyncio.wait_for(child.cleanup_started.wait(), timeout=2)
    second = asyncio.create_task(
        getattr(parent, "cleanup_session_adapter")("sess_concurrent_cleanup")
    )
    await asyncio.sleep(0)

    child.cleanup_can_finish.set()
    assert await asyncio.wait_for(first, timeout=2) is True
    assert await asyncio.wait_for(second, timeout=2) is False

    assert child.cleaned is True
    assert getattr(parent, "_session_adapters") == {}
    assert getattr(parent, "_session_adapter_locks") == {}
    assert getattr(parent, "_session_adapter_last_used") == {}
    assert getattr(parent, "_session_adapter_versions") == {}
    assert getattr(parent, "_session_adapter_reload_failures") == {}


@pytest.mark.asyncio
async def test_cleanup_session_adapter_keeps_queued_reconnect_adapter() -> None:
    lock = asyncio.Lock()
    child = _BlockingCleanupChildAdapter()
    replacement = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_reconnect": child},
        _session_adapter_locks={"sess_reconnect": lock},
        _session_adapter_last_used={"sess_reconnect": 1.0},
        _session_adapter_versions={"sess_reconnect": 1},
        _session_adapter_reload_failures={},
    )

    cleanup_task = asyncio.create_task(
        getattr(parent, "cleanup_session_adapter")("sess_reconnect")
    )
    await asyncio.wait_for(child.cleanup_started.wait(), timeout=2)

    async def queued_reconnect() -> None:
        async with lock:
            getattr(parent, "_session_adapters")["sess_reconnect"] = replacement

    reconnect_task = asyncio.create_task(queued_reconnect())
    await asyncio.sleep(0)
    assert reconnect_task.done() is False

    child.cleanup_can_finish.set()
    removed = await asyncio.wait_for(cleanup_task, timeout=2)
    await asyncio.wait_for(reconnect_task, timeout=2)

    assert removed is True
    assert child.cleaned is True
    assert getattr(parent, "_session_adapters") == {"sess_reconnect": replacement}
    assert getattr(parent, "_session_adapter_locks")["sess_reconnect"] is lock


@pytest.mark.asyncio
async def test_idle_eviction_keeps_queued_reconnect_adapter() -> None:
    lock = asyncio.Lock()
    child = _BlockingCleanupChildAdapter()
    replacement = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_idle_reconnect": child},
        _session_adapter_locks={"sess_idle_reconnect": lock},
        _session_adapter_last_used={"sess_idle_reconnect": 1.0},
        _session_adapter_versions={"sess_idle_reconnect": 1},
        _session_adapter_reload_failures={},
        SESSION_ADAPTER_EVICT_BATCH_SIZE=8,
        SESSION_ADAPTER_IDLE_TTL_SEC=1.0,
    )

    eviction_task = asyncio.create_task(
        getattr(parent, "_evict_idle_session_adapters")()
    )
    await asyncio.wait_for(child.cleanup_started.wait(), timeout=2)

    async def queued_reconnect() -> None:
        async with lock:
            getattr(parent, "_session_adapters")["sess_idle_reconnect"] = replacement

    reconnect_task = asyncio.create_task(queued_reconnect())
    await asyncio.sleep(0)
    assert reconnect_task.done() is False

    child.cleanup_can_finish.set()
    await asyncio.wait_for(eviction_task, timeout=2)
    await asyncio.wait_for(reconnect_task, timeout=2)

    assert child.cleaned is True
    assert getattr(parent, "_session_adapters") == {
        "sess_idle_reconnect": replacement
    }
    assert getattr(parent, "_session_adapter_locks")["sess_idle_reconnect"] is lock


@pytest.mark.asyncio
async def test_idle_eviction_skips_locked_adapter_without_waiting() -> None:
    lock = asyncio.Lock()
    await lock.acquire()
    child = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_locked_idle": child},
        _session_adapter_locks={"sess_locked_idle": lock},
        _session_adapter_last_used={"sess_locked_idle": 1.0},
        _session_adapter_versions={"sess_locked_idle": 1},
        _session_adapter_reload_failures={},
        SESSION_ADAPTER_EVICT_BATCH_SIZE=8,
        SESSION_ADAPTER_IDLE_TTL_SEC=1.0,
    )

    eviction_task = asyncio.create_task(
        getattr(parent, "_evict_idle_session_adapters")()
    )
    await asyncio.sleep(0)

    assert eviction_task.done() is True
    assert child.cleaned is False
    assert getattr(parent, "_session_adapters") == {"sess_locked_idle": child}
    assert getattr(parent, "_session_adapter_locks")["sess_locked_idle"] is lock

    lock.release()


class _LiveSubagentControl:
    """Stand-in for openjiuwen SubagentControl with live instances."""

    @staticmethod
    def list_live() -> list[object]:
        return [object()]


class _EmptySubagentControl:
    """Stand-in for openjiuwen SubagentControl without live instances."""

    @staticmethod
    def list_live() -> list[object]:
        return []


class _SubagentChildAdapter(_IdleChildAdapter):
    """Child adapter whose DeepAgent owns a per-session subagent control."""

    def __init__(self, control: object) -> None:
        super().__init__()
        self._control = control

    def get_live_session_instance(self, _session_id: str) -> object:
        return SimpleNamespace(_subagent_controls={"sess_subagents": self._control})


def _make_subagent_adapter(
    control: object | None,
) -> tuple[JiuWenSwarmDeepAdapter, _SubagentChildAdapter]:
    child = _SubagentChildAdapter(control or _EmptySubagentControl())
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_subagents": child},
        _session_adapter_locks={},
        _session_adapter_last_used={"sess_subagents": 1.0},
        _session_adapter_versions={"sess_subagents": 1},
        _session_adapter_reload_failures={},
        SESSION_ADAPTER_EVICT_BATCH_SIZE=8,
        SESSION_ADAPTER_IDLE_TTL_SEC=1.0,
    )
    return parent, child


@pytest.mark.asyncio
async def test_idle_eviction_keeps_adapter_with_live_subagents() -> None:
    # issue #3625: idle TTL eviction must not cancel_all live subagents.
    parent, child = _make_subagent_adapter(_LiveSubagentControl())

    await getattr(parent, "_evict_idle_session_adapters")()

    assert child.cleaned is False
    assert getattr(parent, "_session_adapters") == {"sess_subagents": child}


@pytest.mark.asyncio
async def test_idle_eviction_removes_adapter_without_live_subagents() -> None:
    parent, child = _make_subagent_adapter(None)

    evicted = await getattr(parent, "_evict_idle_session_adapters")()

    assert evicted == 1
    assert child.cleaned is True
    assert getattr(parent, "_session_adapters") == {}


@pytest.mark.asyncio
async def test_idle_eviction_honors_explicit_batch_size() -> None:
    children = {f"sess_{index}": _IdleChildAdapter() for index in range(5)}
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters=dict(children),
        _session_adapter_locks={},
        _session_adapter_last_used={sid: 1.0 for sid in children},
        _session_adapter_versions={sid: 1 for sid in children},
        _session_adapter_reload_failures={},
        SESSION_ADAPTER_EVICT_BATCH_SIZE=3,
        SESSION_ADAPTER_IDLE_TTL_SEC=1.0,
    )

    default_evicted = await getattr(parent, "_evict_idle_session_adapters")()
    assert default_evicted == 3
    assert len(getattr(parent, "_session_adapters")) == 2

    sweep_evicted = await getattr(parent, "evict_idle_session_adapters")(batch_size=32)
    assert sweep_evicted == 2
    assert getattr(parent, "_session_adapters") == {}


def test_session_has_live_subagents_without_agent_or_controls() -> None:
    child = _IdleChildAdapter()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={"sess_no_agent": child},
        _session_adapter_last_used={"sess_no_agent": 1.0},
    )

    # _IdleChildAdapter has no get_live_session_instance -> no DeepAgent.
    assert getattr(parent, "_session_has_live_subagents")("sess_no_agent") is False
    assert getattr(parent, "_session_has_live_subagents")("sess_missing") is False


def test_subagent_control_attr_name_contract() -> None:
    # Contract test: _session_has_live_subagents hardcodes the openjiuwen
    # private attribute name "_subagent_controls" (getattr-based, so an
    # upstream rename silently disables the idle-eviction guard and
    # regresses issue #3625). Pin the upstream constant so a rename fails
    # loudly here first — fix by syncing the string in interface_deep.py.
    from openjiuwen.harness.tools.subagent._control_registry import _CONTROL_ATTR

    assert _CONTROL_ATTR == "_subagent_controls"


@pytest.mark.asyncio
async def test_schedule_idle_session_eviction_coalesces_requests() -> None:
    """请求路径调度回收：同一父 Adapter 只允许一个后台扫任务在飞。"""
    evict = AsyncMock()
    parent = _make_adapter(
        _is_session_scoped_adapter=False,
        _session_adapters={},
        _session_adapter_locks={},
        _session_adapter_last_used={},
        _session_adapter_versions={},
        _session_adapter_reload_failures={},
        _idle_eviction_task=None,
        _evict_idle_session_adapters=evict,
    )

    parent._schedule_idle_session_eviction()
    first_task = parent._idle_eviction_task
    assert first_task is not None
    parent._schedule_idle_session_eviction()
    assert parent._idle_eviction_task is first_task

    await asyncio.wait_for(first_task, timeout=2)
    evict.assert_awaited_once()

    # A finished sweep allows scheduling a fresh one.
    parent._schedule_idle_session_eviction()
    second_task = parent._idle_eviction_task
    assert second_task is not None and second_task is not first_task
    await asyncio.wait_for(second_task, timeout=2)
    assert evict.await_count == 2


@pytest.mark.asyncio
async def test_idle_session_eviction_propagates_cancellation() -> None:
    parent = _make_adapter(
        _evict_idle_session_adapters=AsyncMock(side_effect=asyncio.CancelledError),
    )
    with pytest.raises(asyncio.CancelledError):
        await parent._run_idle_session_eviction()


@pytest.mark.asyncio
async def test_schedule_idle_session_eviction_ignores_session_scoped_adapter() -> None:
    """session-scoped 子 Adapter 没有 idle 回收语义，也不得创建后台任务。"""
    parent = _make_adapter(_is_session_scoped_adapter=True, _idle_eviction_task=None)

    parent._schedule_idle_session_eviction()

    assert parent._idle_eviction_task is None
