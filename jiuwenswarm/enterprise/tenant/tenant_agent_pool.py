# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""多租户 AgentManager 池，按 ``tenant_key`` 缓存实例.

``tenant_key = md5("{group_id}::{bot_id}::{user_id}")``（见 ``build_tenant_key``）。
缺省字段补 ``\"default\"``，个人版在三元组缺失时仍可兼容为单一逻辑租户。
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager
from typing import Any, ClassVar

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.enterprise.tenant.tenant_paths import (
    build_tenant_key,
    get_multi_tenant_user_workspace_dir,
    normalize_tenant_key_part,
    seed_tenant_agent_workspace,
)
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.enterprise.capabilities.workspace.asset_reconciler import (
    ControlPlaneAssetSync,
)
from jiuwenswarm.enterprise.tenant.async_lru_cache import AsyncLRUCache
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.server.runtime.agent_manager import AgentManager

logger = logging.getLogger(__name__)

# 企业版池默认上限；可用 AGENT_POOL_MAX_SIZE / AGENT_POOL_TTL 覆盖。
# 设为 0 或负数 / 空串表示不限制（与个人版一致）。
_ENTERPRISE_POOL_MAX_SIZE_DEFAULT = 100
_ENTERPRISE_POOL_TTL_DEFAULT = 600


def _parse_agent_pool_limit_env(name: str, default: int) -> int | None:
    """Parse a pool limit env var.

    Returns ``None`` for unlimited (empty / non-positive). Invalid values fall
    back to ``default``.
    """
    raw = os.getenv(name)
    if raw is None:
        return default
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = int(text)
    except ValueError:
        logger.warning(
            "[TenantAgentPool] invalid %s=%r, fallback to %s",
            name,
            raw,
            default,
        )
        return default
    if value <= 0:
        return None
    return value


def resolve_agent_pool_cache_limits(
    *,
    cache_max_size: int | None = None,
    cache_ttl: int | None = None,
    enterprise: bool | None = None,
) -> tuple[int | None, int | None]:
    """Resolve AgentManager LRU limits for the current edition.

    Personal edition keeps unlimited cache unless the caller passes explicit
    limits. Enterprise edition defaults to env-backed caps.
    """
    if enterprise is None:
        enterprise = is_enterprise()
    if not enterprise:
        return cache_max_size, cache_ttl

    max_size = (
        cache_max_size
        if cache_max_size is not None
        else _parse_agent_pool_limit_env(
            "AGENT_POOL_MAX_SIZE", _ENTERPRISE_POOL_MAX_SIZE_DEFAULT
        )
    )
    ttl = (
        cache_ttl
        if cache_ttl is not None
        else _parse_agent_pool_limit_env(
            "AGENT_POOL_TTL", _ENTERPRISE_POOL_TTL_DEFAULT
        )
    )
    return max_size, ttl


class TenantAgentPool:
    """多租户 AgentManager 管理器，由所属 Runtime 创建并清理.

    职责：
    1. 按 ``tenant_key`` 用 LRU 创建 / 缓存多个 ``AgentManager``
    2. 请求进入时绑定 ``TenantContext``，再分发到对应 Manager
    3. 管理实例生命周期（cleanup / 测试重置）

    Runtime uses an owned pool so closing one Runtime cannot clear another.
    The legacy singleton helpers remain available to compatibility callers.

    每个 AgentManager 仍管理该租户内多个 Agent（按 channel_id 等区分）。
    """

    _instance: ClassVar[TenantAgentPool | None] = None

    def __init__(
        self,
        cache_max_size: int | None = None,
        cache_ttl: int | None = None,
    ) -> None:
        # 个人版默认不限制；企业版用 AGENT_POOL_MAX_SIZE / AGENT_POOL_TTL（默认 100 / 600s）。
        # 默认 tenant_key 在 cache 内 pinned：不参与 TTL/容量淘汰（见 _new_agent_wrappers）。
        resolved_max_size, resolved_ttl = resolve_agent_pool_cache_limits(
            cache_max_size=cache_max_size,
            cache_ttl=cache_ttl,
        )
        self._cache_max_size = resolved_max_size
        self._cache_ttl = resolved_ttl
        self._agent_wrappers = self._new_agent_wrappers()
        self._heartbeat_service: Any | None = None
        self._locks: dict[Hashable, asyncio.Lock] = {}
        self._lock_loops: dict[Hashable, asyncio.AbstractEventLoop] = {}
        self._global_lock = asyncio.Lock()
        # 强引用 put_nowait 触发的 dispose Task，避免 asyncio 弱引用导致 cleanup 未跑完被 GC。
        self._dispose_tasks: set[asyncio.Task[None]] = set()
        self._asset_sync = ControlPlaneAssetSync()
        if is_enterprise():
            logger.info(
                "[TenantAgentPool] enterprise cache limits: max_size=%s ttl_seconds=%s",
                resolved_max_size,
                resolved_ttl,
            )

    def _new_agent_wrappers(self) -> AsyncLRUCache:
        # 默认槽是进程 bootstrap / get_default_manager 依赖，不参与 TTL 与容量淘汰。
        return AsyncLRUCache(
            max_size=self._cache_max_size,
            ttl_seconds=self._cache_ttl,
            on_evict=self._on_agent_wrapper_evicted,
            pinned_keys=(build_tenant_key(),),
        )

    @classmethod
    def get_instance(cls) -> "TenantAgentPool":
        """获取单例实例."""
        if cls._instance is None:
            cls._instance = cls()
            logger.info("[TenantAgentPool] Created singleton instance")
        return cls._instance

    @classmethod
    def peek_instance(cls) -> "TenantAgentPool | None":
        """返回已初始化的单例；若尚未创建则返回 None（不触发构造）."""
        return cls._instance

    def set_heartbeat_service(self, service: Any | None) -> None:
        """Bind the process-owned Heartbeat service to every pooled Manager.

        New, adopted and LRU-rebuilt Managers inherit the binding so
        non-default tenants expose the same Team admission/round ownership as
        the bootstrap default tenant.  Eviction/cleanup must not unbind the
        process-level service: that would clear it for other live Managers.
        """
        self._heartbeat_service = service
        for manager in list(self._agent_wrappers.snapshot_values_nowait()):
            self._apply_heartbeat_service(manager, service)

    @staticmethod
    def _apply_heartbeat_service(manager: Any, service: Any | None) -> None:
        setter = getattr(manager, "set_heartbeat_service", None)
        if callable(setter):
            setter(service)

    def _bind_heartbeat_if_configured(self, manager: Any) -> None:
        if self._heartbeat_service is not None:
            self._apply_heartbeat_service(manager, self._heartbeat_service)

    def reset_runtime_state(self) -> None:
        """清空 LRU 与创建锁（测试 / 单例重置用公开入口）."""
        try:
            # 保留已解析的限额与 on_evict，避免 reset 后企业版变成无限池
            self._agent_wrappers = self._new_agent_wrappers()
        except Exception:
            logger.debug(
                "[TenantAgentPool] reset_runtime_state cache replace failed",
                exc_info=True,
            )
        self._locks.clear()
        self._lock_loops.clear()
        self._asset_sync.reset_cache()

    async def touch_manager_if_same(
        self, tenant_key: str, manager: AgentManager
    ) -> bool:
        """若池中仍是同一 Manager，则续约 LRU 访问时间."""
        return await self._agent_wrappers.touch_if_same(tenant_key, manager)

    async def touch_managers_hosting_team_runs(self, live_sessions: set[str]) -> int:
        """续约宿主 ``live_sessions`` 会话的 Manager 槽位，返回续约数量.

        后台 team run（swarmflow 执行 / 人工审批挂起）不经过
        ``tenant_scope``，其 Manager 的滑动 TTL 会一直老化；下一个前台
        请求的缓存探测命中过期槽后重建 Manager，淘汰回调随即清空旗下
        全部 agent——挂起中的 run 执行上下文被进程内杀死
        （B_20261221_2120 缺陷 B）。run 存活期由 run keepalive 扫描周期
        传入存活会话集（流任务新鲜度过滤后的 targets，防止已完成工作流
        的泄漏注册把 Manager 槽位永久钉住），只续约实际宿主；空闲
        Manager 照常老化淘汰。
        """
        touched = 0
        for cache_key in await self._agent_wrappers.keys():
            manager = self._agent_wrappers.get_nowait(cache_key)
            if manager is None:
                continue
            getter = getattr(manager, "managed_session_ids", None)
            if not callable(getter) or not (getter() & live_sessions):
                continue
            if await self._agent_wrappers.touch_if_same(cache_key, manager):
                touched += 1
        if touched:
            logger.debug(
                "[TenantAgentPool] touched %d manager(s) hosting live team runs",
                touched,
            )
        return touched

    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（仅用于测试）."""
        if cls._instance is not None:
            logger.info("[TenantAgentPool] Resetting singleton instance")
            cls._instance.reset_runtime_state()
        cls._instance = None

    def _get_lock(self, cache_key: Hashable) -> asyncio.Lock:
        """按 cache_key 取创建锁；若 event loop 已切换则重建锁."""
        current_loop = asyncio.get_running_loop()
        if cache_key not in self._locks:
            self._locks[cache_key] = asyncio.Lock()
            self._lock_loops[cache_key] = current_loop
        else:
            stored_loop = self._lock_loops.get(cache_key)
            if stored_loop is not current_loop:
                self._locks[cache_key] = asyncio.Lock()
                self._lock_loops[cache_key] = current_loop
        return self._locks[cache_key]

    def _drop_stale_locks(self, active_keys: set[Hashable]) -> None:
        """回收缓存中已不存在、且当前无人持有的 per-key 锁."""
        stale_keys = [key for key in self._locks if key not in active_keys]
        for stale_key in stale_keys:
            lock = self._locks.get(stale_key)
            if lock is not None and (
                lock.locked() or getattr(lock, "_waiters", None)
            ):
                continue
            self._locks.pop(stale_key, None)
            self._lock_loops.pop(stale_key, None)

    async def _dispose_evicted_manager(
        self, cache_key: Hashable, agent_manager: Any
    ) -> None:
        """Cleanup an AgentManager already removed from the LRU cache."""
        cleanup = getattr(agent_manager, "cleanup", None)
        if not callable(cleanup):
            return
        try:
            await cleanup()
        except Exception as exc:
            logger.warning(
                "[TenantAgentPool] cleanup after evict failed for %s: %s",
                cache_key,
                exc,
            )

    async def _on_agent_wrapper_evicted(
        self, cache_key: Hashable, agent_manager: Any
    ) -> None:
        """容量 / TTL / 同键覆盖自动淘汰后的清理."""
        logger.info(
            "[TenantAgentPool] AgentManager auto-evicted from cache: key=%s",
            cache_key,
        )
        await self._dispose_evicted_manager(cache_key, agent_manager)

    def _schedule_dispose_evicted(
        self, evicted: list[tuple[Hashable, Any]]
    ) -> None:
        """Sync 路径（put_nowait）触发的淘汰：有 loop 则异步 cleanup."""
        if not evicted:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        for cache_key, agent_manager in evicted:
            logger.info(
                "[TenantAgentPool] AgentManager evicted via put_nowait: key=%s",
                cache_key,
            )
            if loop is None or loop.is_closed():
                logger.warning(
                    "[TenantAgentPool] no running loop; skip async cleanup for key=%s",
                    cache_key,
                )
                continue
            task = loop.create_task(
                self._dispose_evicted_manager(cache_key, agent_manager),
                name=f"tenant-pool-dispose:{cache_key}",
            )
            self._dispose_tasks.add(task)
            task.add_done_callback(self._dispose_tasks.discard)

    @staticmethod
    def normalize_part(value: str | None, *, default: str = "default") -> str:
        """归一化三元组字段：空则回落 default."""
        return normalize_tenant_key_part(value, default=default)

    @staticmethod
    def _pool_key(tenant_key: str | None = None) -> str:
        """池缓存键：个人版永远收敛到默认槽；企业版才按租户区分.

        个人版进程内只保留一个 AgentManager，避免 user_id / IM 三元组把内存
        状态拆开，同时落盘仍共用 ``~/.jiuwenswarm``。
        """
        if not is_enterprise():
            return build_tenant_key()
        key = str(tenant_key).strip() if tenant_key is not None else ""
        return key or build_tenant_key()

    @classmethod
    def extract_tenant_key(cls, request: Any) -> str:
        """从请求三元组拼出 tenant_key（有则用、无则 default）.

        个人版忽略请求身份，固定返回默认 ``build_tenant_key()``，保证单 Manager。
        实现见 :mod:`jiuwenswarm.enterprise.tenant.tenant_identity`（Front 控制面可安全复用，不拉 AgentManager）。
        """
        from jiuwenswarm.enterprise.tenant.tenant_identity import extract_tenant_key

        return extract_tenant_key(request)

    @classmethod
    def extract_triple(cls, request: Any) -> tuple[str, str, str]:
        """从请求提取 (group_id, bot_id, user_id)，缺省补 default.

        见 :func:`jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple`。
        """
        from jiuwenswarm.enterprise.tenant.tenant_identity import extract_triple

        return extract_triple(request)

    async def _reconcile_tenant_workspace_assets(
        self,
        tenant_key: str,
        *,
        group_id: str | None = None,
        bot_id: str | None = None,
        user_id: str | None = None,
        force: bool = False,
    ) -> None:
        """Converge tenant workspace assets from control-plane PG desired state."""
        if not is_enterprise() or not self._asset_sync.is_enabled():
            return
        resolved_group = group_id or TenantContext.current_group_id()
        resolved_bot = bot_id or TenantContext.current_bot_id() or "default"
        resolved_user = user_id or TenantContext.current_user_id()
        if not resolved_group or not resolved_user:
            return
        tenant_root = get_multi_tenant_user_workspace_dir(tenant_key)
        workspace = tenant_root / "agent" / "workspace"
        await self._asset_sync.reconcile_workspace(
            workspace,
            tenant_id=resolved_group,
            user_id=resolved_user,
            assistant_id=resolved_bot,
            force=force,
        )

    async def _ensure_agent_manager(self, tenant_key: str) -> AgentManager:
        """确保 ``tenant_key`` 对应的 AgentManager 已创建（双检锁 + LRU）."""
        cache_key = tenant_key
        lock = self._get_lock(cache_key)
        async with lock:
            cached = await self._agent_wrappers.get(cache_key)
            if cached is not None:
                if is_enterprise():
                    await self._ensure_tenant_mcp_builtins(tenant_key)
                    await self._reconcile_tenant_workspace_assets(tenant_key)
                return cached

            logger.info(
                "[TenantAgentPool] creating AgentManager tenant_key=%s enterprise=%s",
                tenant_key,
                is_enterprise(),
            )
            # 企业版：懒建 workspace_{tenant_key} 并补种模板；个人版路径不变，无需播种
            if is_enterprise():
                tenant_root = get_multi_tenant_user_workspace_dir(tenant_key)
                await asyncio.to_thread(seed_tenant_agent_workspace, tenant_root)
                await self._reconcile_tenant_workspace_assets(tenant_key, force=True)

            manager = AgentManager()
            self._bind_heartbeat_if_configured(manager)
            await self._agent_wrappers.put(cache_key, manager)

            # keys() 会触发过期淘汰和 cleanup，放在全局锁外，避免占住其它租户创建。
            active_keys = set(await self._agent_wrappers.keys())
            async with self._global_lock:
                self._drop_stale_locks(active_keys)

            return manager

    async def _ensure_tenant_mcp_builtins(self, tenant_key: str) -> None:
        """Keep an existing tenant's mcp_builtins copy aligned with the seed.

        Manager creation already seeds the workspace. Cached managers skip
        that path, so later requests still install or upgrade the tenant copy
        when the bundled seed is missing or newer.
        """
        from jiuwenswarm.common.utils import mcp_builtins_seed_update_needed

        tenant_root = get_multi_tenant_user_workspace_dir(tenant_key)
        workspace = tenant_root / "agent" / "workspace"
        if not mcp_builtins_seed_update_needed(workspace):
            return
        await asyncio.to_thread(seed_tenant_agent_workspace, tenant_root)

    async def adopt_manager(
        self, tenant_key: str, manager: AgentManager
    ) -> AgentManager:
        """若槽位为空，将已有 Manager 登记到 ``tenant_key``（不覆盖）.

        供启动路径兼容；新路径优先 :meth:`put_nowait` 在 ``AgentRuntime.__init__``
        同步登记默认租户。个人版始终落到默认槽。
        """
        key = self._pool_key(tenant_key)
        lock = self._get_lock(key)
        async with lock:
            cached = await self._agent_wrappers.get(key)
            if cached is not None:
                return cached
            self._bind_heartbeat_if_configured(manager)
            await self._agent_wrappers.put(key, manager)
            return manager

    def put_nowait(
        self, tenant_key: str | None, manager: AgentManager
    ) -> AgentManager:
        """同步登记 Manager（``__init__`` / 尚不能 await 的路径）.

        若该 key 已有实例则返回已有实例，不覆盖。个人版始终落到默认槽。
        触顶淘汰时调度被踢 Manager 的 cleanup。
        """
        key = self._pool_key(tenant_key)
        cached = self._agent_wrappers.get_nowait(key)
        # 接受 duck-typed Manager（单测 fake），不强制 isinstance(AgentManager)。
        if cached is not None:
            return cached
        self._bind_heartbeat_if_configured(manager)
        evicted = self._agent_wrappers.put_nowait(key, manager)
        self._schedule_dispose_evicted(evicted)
        return manager

    def get_manager_nowait(
        self, tenant_key: str | None = None
    ) -> AgentManager | None:
        """同步读取已有 Manager，不创建. 个人版始终读默认槽."""
        key = self._pool_key(tenant_key)
        cached = self._agent_wrappers.get_nowait(key)
        return cached if cached is not None else None

    async def get_agent_manager(self, tenant_key: str | None = None) -> AgentManager:
        """获取指定租户的 AgentManager（不存在则懒创建）. 个人版始终默认槽."""
        return await self._ensure_agent_manager(self._pool_key(tenant_key))

    async def get_cached_agent_manager(
        self, tenant_key: str | None = None
    ) -> AgentManager | None:
        """异步读取已有 Manager，不自动创建.

        控制面 handler 与缓存同 loop，须 await；不可在同 loop 上同步 future.result。
        个人版始终读默认槽。
        """
        return await self._agent_wrappers.get(self._pool_key(tenant_key))

    @asynccontextmanager
    async def tenant_scope(self, request: Any):
        """绑定 TenantContext（含明文三元组），yield Manager；退出时 reset 并续约 LRU."""
        from jiuwenswarm.enterprise.tenant.tenant_identity import extract_triple

        tenant_key = self.extract_tenant_key(request)
        group_id, bot_id, user_id = extract_triple(request)
        ctx = TenantContext.bind(
            tenant_key, group_id=group_id, bot_id=bot_id, user_id=user_id
        )
        try:
            manager = await self._ensure_agent_manager(tenant_key)
            try:
                yield manager
            finally:
                await self._agent_wrappers.touch_if_same(tenant_key, manager)
        finally:
            ctx.reset()

    async def process_message(self, request: AgentRequest) -> AgentResponse:
        """处理非流式请求：进租户作用域后分发到对应 AgentManager.

        Args:
            request: AgentRequest 对象

        Returns:
            AgentResponse 对象
        """
        try:
            logger.info(
                "[TenantAgentPool] process_message request_id=%s channel_id=%s "
                "tenant_key=%s",
                request.request_id,
                request.channel_id,
                self.extract_tenant_key(request),
            )
            async with self.tenant_scope(request) as agent_manager:
                return await agent_manager.process_message(request)
        except Exception as e:
            logger.error(
                "[TenantAgentPool] Error in process_message: %s", e, exc_info=True
            )
            raise

    async def process_message_stream(
        self, request: AgentRequest
    ) -> AsyncIterator[Any]:
        """处理流式请求：进租户作用域后分发到对应 AgentManager.

        Args:
            request: AgentRequest 对象

        Yields:
            AgentResponseChunk 对象
        """
        try:
            logger.info(
                "[TenantAgentPool] process_message_stream request_id=%s "
                "channel_id=%s tenant_key=%s",
                request.request_id,
                request.channel_id,
                self.extract_tenant_key(request),
            )
            async with self.tenant_scope(request) as agent_manager:
                async for chunk in agent_manager.process_message_stream(request):
                    yield chunk
        except Exception as e:
            logger.error(
                "[TenantAgentPool] Error in process_message_stream: %s",
                e,
                exc_info=True,
            )
            raise

    async def reload_tenant_config(
        self,
        tenant_key: str,
        config_base: Any = None,
        env_overrides: dict | None = None,
    ) -> None:
        """重新加载指定租户的 Agent 配置（懒创建 Manager 后调用 reload）."""
        manager = await self._ensure_agent_manager(tenant_key)
        ctx = TenantContext.bind(tenant_key)
        try:
            reload = getattr(manager, "reload_agents_config", None)
            if callable(reload):
                await reload(config_base, env_overrides)
        finally:
            ctx.reset()

    async def cleanup(self) -> None:
        """清理所有缓存的 AgentManager（shutdown 或重置）."""
        logger.info("[TenantAgentPool] Cleaning up...")
        # 用 snapshot（不过滤过期、不删条目），避免 keys()/get() 在 TTL 下
        # 先丢掉过期项导致跳过 manager.cleanup()。
        # 接受 duck-typed Manager（单测 fake），不强制 isinstance。
        managers = self._agent_wrappers.snapshot_values_nowait()
        for manager in managers:
            cleanup = getattr(manager, "cleanup", None)
            if not callable(cleanup):
                continue
            try:
                await cleanup()
            except Exception as e:
                logger.warning(
                    "[TenantAgentPool] AgentManager cleanup failed: %s",
                    e,
                )
        await self._agent_wrappers.clear()
        self._locks.clear()
        self._lock_loops.clear()
        self._asset_sync.reset_cache()
        logger.info("[TenantAgentPool] Cleanup complete")

    def iter_agent_managers_nowait(self) -> list[AgentManager]:
        """同步快照当前缓存中的 AgentManager（不创建新实例）."""
        return list(self._agent_wrappers.snapshot_values_nowait())

    async def get_agent_count(self) -> int:
        """当前活跃的 AgentManager 实例数量."""
        return len(self._agent_wrappers)
