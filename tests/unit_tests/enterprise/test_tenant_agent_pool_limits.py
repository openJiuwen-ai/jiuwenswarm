# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentManager 池限额解析与自动淘汰边界。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.enterprise.tenant.async_lru_cache import AsyncLRUCache
from jiuwenswarm.enterprise.tenant.tenant_agent_pool import (
    TenantAgentPool,
    resolve_agent_pool_cache_limits,
)


def test_resolve_limits_personal_stays_unlimited():
    assert resolve_agent_pool_cache_limits(enterprise=False) == (None, None)


def test_resolve_limits_explicit_wins_over_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AGENT_POOL_MAX_SIZE", "50")
    monkeypatch.setenv("AGENT_POOL_TTL", "30")
    assert resolve_agent_pool_cache_limits(
        cache_max_size=7,
        cache_ttl=9,
        enterprise=True,
    ) == (7, 9)


def test_resolve_limits_enterprise_env_boundaries(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("AGENT_POOL_MAX_SIZE", raising=False)
    monkeypatch.delenv("AGENT_POOL_TTL", raising=False)
    assert resolve_agent_pool_cache_limits(enterprise=True) == (100, 600)

    monkeypatch.setenv("AGENT_POOL_MAX_SIZE", "")
    monkeypatch.setenv("AGENT_POOL_TTL", "0")
    assert resolve_agent_pool_cache_limits(enterprise=True) == (None, None)

    monkeypatch.setenv("AGENT_POOL_MAX_SIZE", "abc")
    monkeypatch.setenv("AGENT_POOL_TTL", "-1")
    assert resolve_agent_pool_cache_limits(enterprise=True) == (100, None)


@pytest.mark.asyncio
async def test_put_if_absent_does_not_replace_or_evict():
    replaced: list[tuple[object, object]] = []

    async def on_evict(key, value):
        replaced.append((key, value))

    cache = AsyncLRUCache(max_size=1, on_evict=on_evict)
    await cache.put("a", 1)
    assert await cache.put_if_absent("a", 2) is False
    assert await cache.get("a") == 1
    assert replaced == []
    assert await cache.put_if_absent("b", 3) is True
    assert await cache.get("b") == 3


@pytest.mark.asyncio
async def test_put_capacity_evict_triggers_on_evict():
    evicted: list[tuple[object, object]] = []

    async def on_evict(key, value):
        evicted.append((key, value))

    cache = AsyncLRUCache(max_size=1, on_evict=on_evict)
    await cache.put("a", "old")
    await cache.put("b", "new")
    assert await cache.get("a") is None
    assert await cache.get("b") == "new"
    assert evicted == [("a", "old")]


@pytest.mark.asyncio
async def test_pop_remove_clear_do_not_trigger_on_evict():
    evicted: list[tuple[object, object]] = []

    async def on_evict(key, value):
        evicted.append((key, value))

    cache = AsyncLRUCache(max_size=10, on_evict=on_evict)
    await cache.put("a", 1)
    await cache.put("b", 2)
    assert await cache.pop("a") == 1
    await cache.remove("b")
    await cache.put("c", 3)
    await cache.clear()
    assert evicted == []


@pytest.mark.asyncio
async def test_pool_auto_evict_calls_cleanup():
    pool = TenantAgentPool(cache_max_size=1, cache_ttl=None)
    first = SimpleNamespace(cleanup=AsyncMock())
    second = SimpleNamespace(cleanup=AsyncMock())

    await pool._agent_wrappers.put("t1", first)
    await pool._agent_wrappers.put("t2", second)

    assert await pool._agent_wrappers.get("t1") is None
    assert await pool._agent_wrappers.get("t2") is second
    first.cleanup.assert_awaited_once()
    second.cleanup.assert_not_called()


@pytest.mark.asyncio
async def test_put_nowait_capacity_schedules_cleanup(
    monkeypatch: pytest.MonkeyPatch,
):
    # 企业版才会按传入 tenant_key 分槽；个人版会收敛到同一默认键。
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_agent_pool.is_enterprise",
        lambda: True,
    )
    pool = TenantAgentPool(cache_max_size=1, cache_ttl=None)
    first = SimpleNamespace(cleanup=AsyncMock())
    second = SimpleNamespace(cleanup=AsyncMock())

    assert pool.put_nowait("t1", first) is first
    assert pool.put_nowait("t2", second) is second
    assert pool.get_manager_nowait("t1") is None
    assert pool.get_manager_nowait("t2") is second
    # create_task 返回值须挂在池上，避免弱引用导致 cleanup 未跑完被回收
    pending = list(pool._dispose_tasks)
    assert len(pending) >= 1

    await asyncio.gather(*pending)
    # done_callback(discard) 经 call_soon 调度，再让出一次事件循环
    await asyncio.sleep(0)
    first.cleanup.assert_awaited_once()
    second.cleanup.assert_not_called()
    assert pool._dispose_tasks == set()


def test_reset_runtime_state_keeps_resolved_limits(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_agent_pool.is_enterprise",
        lambda: True,
    )
    monkeypatch.delenv("AGENT_POOL_MAX_SIZE", raising=False)
    monkeypatch.delenv("AGENT_POOL_TTL", raising=False)

    pool = TenantAgentPool()
    assert pool._cache_max_size == 100
    assert pool._cache_ttl == 600
    pool.reset_runtime_state()
    assert pool._agent_wrappers._max_size == 100
    assert pool._agent_wrappers._ttl == 600
    # bound method 每次取属性都是新对象，比 __func__ / __self__
    on_evict = pool._agent_wrappers._on_evict
    assert on_evict is not None
    assert getattr(on_evict, "__func__", None) is TenantAgentPool._on_agent_wrapper_evicted
    assert getattr(on_evict, "__self__", None) is pool


@pytest.mark.asyncio
async def test_put_nowait_returns_evicted_from_cache():
    cache = AsyncLRUCache(max_size=1)
    assert cache.put_nowait("a", 1) == []
    evicted = cache.put_nowait("b", 2)
    assert evicted == [("a", 1)]
    assert await cache.get("b") == 2


@pytest.mark.asyncio
async def test_pinned_key_skips_ttl_and_capacity():
    evicted: list[tuple[object, object]] = []

    async def on_evict(key, value):
        evicted.append((key, value))

    cache = AsyncLRUCache(
        max_size=1,
        ttl_seconds=1,
        on_evict=on_evict,
        pinned_keys=("default",),
    )
    await cache.put("default", "seed")
    await cache.put("t1", "one")
    # 触顶应踢非 pinned 的 t1，而不是 default；再写入 t2 踢 t1
    await cache.put("t2", "two")
    assert await cache.get("default") == "seed"
    assert await cache.get("t1") is None
    assert await cache.get("t2") == "two"
    assert ("default", "seed") not in evicted
    assert ("t1", "one") in evicted

    # 人为把 default 时间戳打旧，TTL 扫描仍应保留
    cache._cache["default"] = ("seed", 0.0)
    assert await cache.get("default") == "seed"
    assert cache.get_nowait("default") == "seed"
    assert "default" in await cache.keys()


@pytest.mark.asyncio
async def test_pool_default_slot_survives_ttl_and_capacity(
    monkeypatch: pytest.MonkeyPatch,
):
    from jiuwenswarm.enterprise.tenant.tenant_paths import build_tenant_key

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_agent_pool.is_enterprise",
        lambda: True,
    )
    default_key = build_tenant_key()
    pool = TenantAgentPool(cache_max_size=1, cache_ttl=1)
    seed = SimpleNamespace(cleanup=AsyncMock(), name="default")
    other = SimpleNamespace(cleanup=AsyncMock(), name="other")
    third = SimpleNamespace(cleanup=AsyncMock(), name="third")

    assert pool.put_nowait(default_key, seed) is seed
    assert pool.put_nowait("u1", other) is other
    assert pool.put_nowait("u2", third) is third

    # 默认槽仍在；u1 被容量淘汰
    assert pool.get_manager_nowait(default_key) is seed
    assert pool.get_manager_nowait("u1") is None
    assert pool.get_manager_nowait("u2") is third

    # TTL：把默认槽时间戳打旧后 get_nowait 仍可读
    pool._agent_wrappers._cache[default_key] = (seed, 0.0)
    assert pool.get_manager_nowait(default_key) is seed

    await asyncio.sleep(0)
    other.cleanup.assert_awaited_once()
    seed.cleanup.assert_not_called()
