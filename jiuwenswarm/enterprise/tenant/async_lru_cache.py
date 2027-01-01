# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Async LRU cache with optional capacity and TTL."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Hashable, Iterable
from typing import Any

logger = logging.getLogger(__name__)


class AsyncLRUCache:
    """带可选过期时间与容量上限的 LRU 缓存（异步并发安全）.

    ``max_size=None`` / ``ttl_seconds=None`` 表示不启用对应限制。

    ``pinned_keys`` 中的键不参与 TTL 过期与容量淘汰（仍可被显式
    ``remove`` / ``pop`` / ``clear`` / 同键覆盖移除）。

    ``max_size`` 只约束**非 pinned** 条目数量；pinned 不占可淘汰名额。

    ``on_evict`` 在容量上限、TTL 过期，以及 ``put`` / ``put_nowait`` 用另一个
    对象覆盖同一键时回调，且发生在释放内部锁之后。显式 ``remove`` / ``clear`` /
    ``pop`` / ``put_if_absent`` 不触发。
    """

    def __init__(
        self,
        max_size: int | None = None,
        ttl_seconds: int | None = None,
        on_evict: Callable[[Hashable, Any], Awaitable[None] | None] | None = None,
        pinned_keys: Iterable[Hashable] | None = None,
    ) -> None:
        self._cache: OrderedDict[Hashable, tuple[Any, float]] = OrderedDict()
        self._max_size = max_size
        self._ttl = ttl_seconds
        self._on_evict = on_evict
        self._pinned_keys: frozenset[Hashable] = frozenset(pinned_keys or ())
        self._lock = asyncio.Lock()

    def _is_pinned(self, key: Hashable) -> bool:
        return key in self._pinned_keys

    def _is_expired(self, key: Hashable, timestamp: float) -> bool:
        if self._is_pinned(key) or self._ttl is None:
            return False
        return time.time() - timestamp > self._ttl

    async def _notify_evicted(self, evicted: list[tuple[Hashable, Any]]) -> None:
        if not evicted or self._on_evict is None:
            return
        for key, value in evicted:
            try:
                result = self._on_evict(key, value)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("[AsyncLRUCache] on_evict failed for key=%s", key)

    def _pop_lru_unpinned(self) -> tuple[Hashable, Any] | None:
        """Remove the least-recently-used non-pinned entry, if any."""
        for key in self._cache:
            if self._is_pinned(key):
                continue
            value, _ts = self._cache.pop(key)
            return key, value
        return None

    def _put_locked(
        self, key: Hashable, value: Any
    ) -> list[tuple[Hashable, Any]]:
        """Write under caller-held lock / sync path; return auto-evicted items."""
        evicted: list[tuple[Hashable, Any]] = []
        if key in self._cache:
            old_value, _old_ts = self._cache.pop(key)
            if old_value is not value:
                evicted.append((key, old_value))
        elif self._max_size is not None and not self._is_pinned(key):
            # max_size 只约束非 pinned 数量；写入 pinned 不触发容量淘汰。
            while True:
                unpinned = sum(1 for k in self._cache if not self._is_pinned(k))
                if unpinned < self._max_size:
                    break
                victim = self._pop_lru_unpinned()
                if victim is None:
                    break
                evicted.append(victim)

        self._cache[key] = (value, time.time())
        return evicted

    async def get(self, key: Hashable) -> Any | None:
        """获取缓存值，如果不存在或已过期则返回 None.

        命中时会刷新访问时间（滑动过期：自最后一次 get/put 起算 ttl）。
        pinned 键忽略 TTL。
        """
        evicted: list[tuple[Hashable, Any]] = []
        value: Any | None = None
        async with self._lock:
            if key not in self._cache:
                return None

            cached_value, timestamp = self._cache[key]
            if self._is_expired(key, timestamp):
                self._cache.pop(key, None)
                evicted.append((key, cached_value))
            else:
                self._cache[key] = (cached_value, time.time())
                self._cache.move_to_end(key)
                value = cached_value

        await self._notify_evicted(evicted)
        return value

    async def put(self, key: Hashable, value: Any) -> None:
        """存入缓存值，如果超过容量则淘汰最久未使用的非 pinned 项."""
        async with self._lock:
            evicted = self._put_locked(key, value)
        await self._notify_evicted(evicted)

    async def put_if_absent(self, key: Hashable, value: Any) -> bool:
        """键空缺时写入并刷新时间戳。不淘汰其它项，不触发 ``on_evict``."""
        async with self._lock:
            if key in self._cache:
                return False
            self._cache[key] = (value, time.time())
            self._cache.move_to_end(key)
            return True

    async def touch_if_same(self, key: Hashable, value: Any) -> bool:
        """若 key 存在且缓存值与 value 为同一对象，则刷新访问时间.

        用于请求结束时续约 TTL，避免无条件 put 用旧实例覆盖并发创建的新实例。
        同一对象仍挂在 cache 上时，即使时间戳已过期也会续期（执行期间无 get 触达）。
        """
        async with self._lock:
            if key not in self._cache:
                return False

            cached_value, _timestamp = self._cache[key]
            if cached_value is not value:
                return False

            self._cache[key] = (value, time.time())
            self._cache.move_to_end(key)
            return True

    async def remove(self, key: Hashable) -> None:
        """删除缓存项（不触发 ``on_evict``）."""
        async with self._lock:
            self._cache.pop(key, None)

    async def pop(self, key: Hashable) -> Any | None:
        """删除并返回缓存值（不触发 ``on_evict``；不存在则返回 None）."""
        async with self._lock:
            entry = self._cache.pop(key, None)
            if entry is None:
                return None
            return entry[0]

    async def clear(self) -> None:
        """清空缓存（不触发 ``on_evict``）."""
        async with self._lock:
            self._cache.clear()

    def __len__(self) -> int:
        return len(self._cache)

    def snapshot_values_nowait(self) -> list[Any]:
        """Return cached values for sync callers (best-effort, no async lock).

        Entries are stored as ``(value, timestamp)``; malformed entries are skipped.
        """
        values: list[Any] = []
        for entry in self._cache.values():
            if not isinstance(entry, tuple) or len(entry) < 1:
                continue
            values.append(entry[0])
        return values

    def get_nowait(self, key: Hashable) -> Any | None:
        """Sync read for callers that cannot await (best-effort, no async lock)."""
        entry = self._cache.get(key)
        if entry is None:
            return None
        if not isinstance(entry, tuple) or len(entry) < 2:
            return None
        value, timestamp = entry
        if self._is_expired(key, timestamp):
            return None
        return value

    def put_nowait(self, key: Hashable, value: Any) -> list[tuple[Hashable, Any]]:
        """Sync write for ``__init__`` / early boot (best-effort, no async lock).

        Returns items removed by capacity / same-key replace so callers can
        schedule cleanup (``on_evict`` is not awaited on this path).
        """
        return self._put_locked(key, value)

    async def keys(self) -> list[Hashable]:
        evicted: list[tuple[Hashable, Any]] = []
        async with self._lock:
            if self._ttl is not None:
                expired_keys = [
                    key
                    for key, (_, timestamp) in self._cache.items()
                    if self._is_expired(key, timestamp)
                ]
                for key in expired_keys:
                    cached_value, _ts = self._cache.pop(key)
                    evicted.append((key, cached_value))

        await self._notify_evicted(evicted)
        async with self._lock:
            return list(self._cache.keys())
