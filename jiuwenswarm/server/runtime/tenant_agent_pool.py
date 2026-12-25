from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable, Hashable, Iterable
from functools import partial
from typing import Any, ClassVar

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.utils import (
    AsyncLRUCache,
    get_multi_tenant_user_workspace_dir,
    seed_tenant_agent_workspace,
)
from jiuwenswarm.perf.timing_log import emit_timing
from jiuwenswarm.server.runtime.reload_result import (
    ReloadAggregateResult,
    log_agent_config_hot_reload,
    log_reload_config_changes,
)
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.common.local_env_config import (
    EnvNsIdError,
    apply_env_removals,
    apply_process_baseline_gaps,
    clear_agent_env_ns,
    effective_tip,
    normalize_env_ns_id,
    replace_active_env,
    stage_env_overrides,
)
from jiuwenswarm.server.runtime.sync_agents_configs import (
    AgentSyncResultItem,
    build_agent_result,
    build_agent_spec,
    materialize_sync_env,
    validate_sync_payload,
)
from jiuwenswarm.server.runtime import session_prepare_tracker
from jiuwenswarm.server.runtime.tenant_catalog_registry import TenantCatalogRegistry
from jiuwenswarm.agents.harness.common.rails.skill_credential_injection_rail import (
    coalesce_config_skill_envs,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    infer_multimodal_env_removals,
    sync_multimodal_env_omission_state,
)
from jiuwenswarm.server.runtime.session_owner_routing import bind_request_to_session_owner


logger = logging.getLogger(__name__)


def filter_cached_agent_managers(values: Iterable[Any]) -> list[Any]:
    """Return ``AgentManager`` instances from cache snapshot values."""
    from jiuwenswarm.server.runtime.agent_manager import AgentManager

    managers: list[Any] = []
    for value in values:
        if isinstance(value, AgentManager):
            managers.append(value)
            continue
        if value is not None:
            logger.warning(
                "[TenantAgentPool] skip non-AgentManager cache entry: type=%s",
                type(value).__name__,
            )
    return managers


# 企业版池默认上限；可用 AGENT_POOL_MAX_SIZE / AGENT_POOL_TTL 覆盖。
# 设为 0 或负数表示不限制（与个人版一致）。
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
    """多租户 AgentManager 管理器（单例）.

    根据 agent_id + service_id + workspace_key 维护多个 AgentManager 实例。
    每个 AgentManager 管理该租户内的多个 Agent 实例（按 channel_id 区分）。

    service_id / agent_id 用于路由与 tip；workspace_key 决定数据目录。
    """

    _instance: ClassVar[TenantAgentPool | None] = None

    def __init__(
        self,
        cache_max_size: int | None = None,
        cache_ttl: int | None = None,
    ) -> None:
        # LRU 缓存: key=(agent_id, service_id, workspace_key), value=AgentManager 实例
        # 个人版默认不限制；企业版用 AGENT_POOL_MAX_SIZE / AGENT_POOL_TTL（默认 100 / 600s）
        resolved_max_size, resolved_ttl = resolve_agent_pool_cache_limits(
            cache_max_size=cache_max_size,
            cache_ttl=cache_ttl,
        )
        self._agent_wrappers = AsyncLRUCache(
            max_size=resolved_max_size,
            ttl_seconds=resolved_ttl,
            on_evict=self._on_agent_wrapper_evicted,
        )
        self._locks: dict[Hashable, asyncio.Lock] = {}
        self._lock_loops: dict[Hashable, asyncio.AbstractEventLoop] = {}
        self._global_lock = asyncio.Lock()
        self._sync_lock = asyncio.Lock()
        self._last_sync_revision: dict[str, str] = {}

        self._last_reload_trace_id: str | None = None
        if is_enterprise():
            logger.info(
                "[TenantAgentPool] enterprise cache limits: max_size=%s ttl_seconds=%s",
                resolved_max_size,
                resolved_ttl,
            )

    @classmethod
    def get_instance(cls) -> "TenantAgentPool":
        """获取单例实例."""
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def peek_instance(cls) -> "TenantAgentPool | None":
        """返回已初始化的单例；若尚未创建则返回 None（不触发构造）。"""
        return cls._instance

    # pylint: disable=protected-access
    @classmethod
    def reset_instance(cls) -> None:
        """重置单例（仅用于测试）."""
        if cls._instance:
            # Avoid asyncio.run / fire-and-forget tasks that leave unclosed loops/sockets
            # under pytest filterwarnings=error. Drop cache by replacing the wrapper map.
            try:
                cls._instance._agent_wrappers = AsyncLRUCache(
                    max_size=None,
                    ttl_seconds=None,
                )
            except Exception:
                logger.debug(
                    "[TenantAgentPool] reset_instance cache replace failed",
                    exc_info=True,
                )
            cls._instance._locks.clear()
            cls._instance._lock_loops.clear()
            cls._instance._last_sync_revision.clear()
        TenantCatalogRegistry.reset_for_tests()
        cls._instance = None

    def _get_lock(self, cache_key: Hashable) -> asyncio.Lock:
        current_loop = asyncio.get_running_loop()

        if cache_key not in self._locks:
            self._locks[cache_key] = asyncio.Lock()
            self._lock_loops[cache_key] = current_loop
        else:
            stored_loop = self._lock_loops.get(cache_key)
            if stored_loop is not current_loop:
                old_lock = self._locks[cache_key]
                if old_lock.locked() or getattr(old_lock, '_waiters', None):
                    logger.error(
                        "[TenantAgentPool] Lock for %s has waiters during loop change! "
                        "This may cause data inconsistency.",
                        cache_key
                    )
                self._locks[cache_key] = asyncio.Lock()
                self._lock_loops[cache_key] = current_loop

        return self._locks[cache_key]

    @staticmethod
    def build_service_id(chat_id: str | None, bot_app_id: str | None) -> str:
        """根据 chat_id 和 bot_app_id 构建 service_id."""
        chat = chat_id or "unknown_chat_id"
        bot = bot_app_id or "unknown_bot_app_id"
        return f"{chat}_{bot}"

    async def initialize(self, channel_id: str = "", extra_config: dict[str, Any] | None = None) \
            -> dict[str, Any] | None:
        """初始化默认租户的 AgentManager（主要用于 ACP 通道）."""
        agent_id, service_id, workspace_key = "acp", "global_acp", "workspace_acp"
        agent_manager = await self._ensure_agent_manager(agent_id, service_id, workspace_key)
        return await agent_manager.initialize(channel_id, extra_config)

    def get_client_capabilities(self, channel_id: str = "") -> dict[str, Any]:
        """获取默认租户的客户端能力."""
        agent_manager = self._get_agent_manager_nowait("acp", "global_acp", "workspace_acp")
        if agent_manager is None:
            return {}
        return agent_manager.get_client_capabilities(channel_id)

    def get_agent_nowait(self) -> Any | None:
        """获取默认 Agent 实例（同步，不自动创建）."""
        agent_manager = self._get_agent_manager_nowait("acp", "global_acp", "workspace_acp")
        if agent_manager is None:
            return None
        return agent_manager.get_agent_nowait()

    async def create_session(self, channel_id: str = "", session_id: str | None = None) -> str:
        """创建会话."""
        agent_id, service_id, workspace_key = "acp", "global_acp", "workspace_acp"
        agent_manager = await self._ensure_agent_manager(agent_id, service_id, workspace_key)
        return await agent_manager.create_session(channel_id, session_id)

    async def cleanup(self) -> None:
        """清理所有缓存的 AgentManager 实例（用于 shutdown 或重置）."""
        keys = await self._agent_wrappers.keys()
        for key in keys:
            agent_manager = await self._agent_wrappers.get(key)
            if agent_manager is not None:
                try:
                    await agent_manager.cleanup()
                except Exception as e:
                    logger.warning("[TenantAgentPool] AgentManager cleanup failed for %s: %s", key, e)

        await self._agent_wrappers.clear()
        self._locks.clear()
        self._lock_loops.clear()
        logger.info("[TenantAgentPool] All agent managers and states cleaned up")

    def is_working(self) -> bool:
        """返回是否有任何租户 Agent 正在工作."""
        for agent_manager in self.iter_agent_managers_nowait():
            try:
                if agent_manager.is_working():
                    return True
            except Exception as e:
                logger.warning(
                    "[TenantAgentPool] get working status failed: type=%s error=%s",
                    type(agent_manager).__name__,
                    e,
                )
        return False

    async def cancel_all_inflight_work(self, reason: str = "[gateway ws disconnect] ") -> None:
        """WebSocket 断开时：对每个已缓存 ``AgentManager`` 取消在途任务。"""
        keys = await self._agent_wrappers.keys()
        for key in keys:
            agent_manager = await self._agent_wrappers.get(key)
            if agent_manager is None:
                continue
            try:
                await agent_manager.cancel_all_inflight_work(reason)
            except Exception:
                logger.exception(
                    "[TenantAgentPool] cancel_all_inflight_work failed for key=%s", key
                )

    @staticmethod
    def _reconcile_reload_env_for_tenant(
        *,
        service_id: str,
        agent_id: str,
        env: Any,
        reload_trace_id: str | None = None,
    ) -> dict[str, None]:
        """Multimodal omission reconcile scoped to one ``(service_id, agent_id)`` bag."""
        tip = effective_tip(service_id, agent_id)
        previous_env = dict(tip) if tip else None
        omission_removals = infer_multimodal_env_removals(
            previous_env,
            env if isinstance(env, dict) else None,
            active_env=previous_env if previous_env else None,
            service_id=service_id,
            agent_id=agent_id,
        )
        if omission_removals:
            apply_env_removals(
                omission_removals,
                service_id=service_id,
                agent_id=agent_id,
            )
            log_agent_config_hot_reload(
                logger,
                reload_trace_id=reload_trace_id,
                phase="env_omission_reconcile",
                source="TenantAgentPool",
                agent_id=agent_id,
                service_id=service_id,
                env_removed_by_omission_keys=sorted(omission_removals.keys()),
            )
        sync_multimodal_env_omission_state(
            omission_removals,
            env if isinstance(env, dict) else None,
            service_id=service_id,
            agent_id=agent_id,
        )
        return omission_removals

    @staticmethod
    def _upsert_reload_catalog(
        *,
        service_id: str,
        agent_id: str,
        config: Any,
    ) -> None:
        """Persist a tenant reload snapshot for later cold-start creation."""
        registry = TenantCatalogRegistry.get_instance()
        existing = registry.get(service_id, agent_id)
        config_snapshot = (
            config
            if isinstance(config, dict)
            else (existing.config if existing is not None else {})
        )
        if existing is not None:
            config_snapshot = coalesce_config_skill_envs(config_snapshot, existing.config)
        runtime_snapshot = existing.runtime if existing is not None else {}
        env_snapshot = effective_tip(service_id, agent_id)
        registry.upsert(
            build_agent_spec(
                service_id=service_id,
                agent_id=agent_id,
                config=config_snapshot,
                env=dict(env_snapshot),
                runtime=runtime_snapshot if isinstance(runtime_snapshot, dict) else {},
                revision=(existing.revision or "") if existing is not None else "",
            )
        )

    async def reload_agents_config(
        self,
        config: Any,
        env: Any,
        *,
        reload_trace_id: str | None = None,
    ) -> ReloadAggregateResult:
        """Broadcast reload: reconcile + stage per cached Manager env ns, then configure each."""
        if reload_trace_id:
            self._last_reload_trace_id = reload_trace_id
        registry = TenantCatalogRegistry.get_instance()
        previous_default = registry.get("default", "default")
        log_reload_config_changes(
            logger,
            env=env,
            config=config,
            previous_config=previous_default.config if previous_default is not None else None,
            reload_trace_id=reload_trace_id,
            source="TenantAgentPool",
        )

        env_dict = env if isinstance(env, dict) else None
        keys = await self._agent_wrappers.keys()

        if not keys:
            self._reconcile_reload_env_for_tenant(
                service_id="default",
                agent_id="default",
                env=env_dict,
                reload_trace_id=reload_trace_id,
            )
            stage_env_overrides(env, service_id="default", agent_id="default")
            self._upsert_reload_catalog(
                service_id="default",
                agent_id="default",
                config=config,
            )
            log_agent_config_hot_reload(
                logger,
                reload_trace_id=reload_trace_id,
                phase="cached",
                source="TenantAgentPool",
                note="No AgentManager instances yet, config saved for future creation",
            )
            return ReloadAggregateResult()

        for key in keys:
            agent_manager = await self._agent_wrappers.get(key)
            if agent_manager is None:
                continue
            sid = str(getattr(agent_manager, "env_service_id", "default"))
            aid = str(getattr(agent_manager, "env_agent_id", "default"))
            self._reconcile_reload_env_for_tenant(
                service_id=sid,
                agent_id=aid,
                env=env_dict,
                reload_trace_id=reload_trace_id,
            )
            stage_env_overrides(env, service_id=sid, agent_id=aid)
            self._upsert_reload_catalog(
                service_id=sid,
                agent_id=aid,
                config=config,
            )

        aggregate = ReloadAggregateResult()
        for key in keys:
            agent_manager = await self._agent_wrappers.get(key)
            if agent_manager is None:
                continue
            try:
                result = await agent_manager.reload_agents_config(
                    config, env, reload_trace_id=reload_trace_id
                )
                aggregate.applied += result.applied
                aggregate.deferred += result.deferred
                aggregate.failed.extend(result.failed)
            except Exception:
                logger.exception(
                    "[TenantAgentPool] reload_agents_config failed for key=%s", key
                )
                aggregate.failed.append({"session": str(key), "error": "tenant reload failed"})
        return aggregate

    async def reload_tenant_config(
        self,
        agent_id: str,
        service_id: str,
        config: Any,
        env: Any,
        *,
        reload_trace_id: str | None = None,
    ) -> ReloadAggregateResult:
        """仅对指定租户 (agent_id, service_id) 热重载配置。"""
        if reload_trace_id:
            self._last_reload_trace_id = reload_trace_id
        registry = TenantCatalogRegistry.get_instance()
        existing = registry.get(service_id, agent_id)
        log_reload_config_changes(
            logger,
            env=env,
            config=config,
            previous_config=existing.config if existing is not None else None,
            reload_trace_id=reload_trace_id,
            source="TenantAgentPool",
        )
        self._reconcile_reload_env_for_tenant(
            service_id=service_id,
            agent_id=agent_id,
            env=env if isinstance(env, dict) else None,
            reload_trace_id=reload_trace_id,
        )
        stage_env_overrides(env, service_id=service_id, agent_id=agent_id)
        self._upsert_reload_catalog(
            service_id=service_id,
            agent_id=agent_id,
            config=config,
        )

        aggregate = ReloadAggregateResult()
        cache_key = self._build_cache_key(agent_id, service_id, "default")
        agent_manager = await self._agent_wrappers.get(cache_key)
        if agent_manager is None:
            log_agent_config_hot_reload(
                logger,
                reload_trace_id=reload_trace_id,
                phase="cached",
                source="TenantAgentPool",
                agent_id=agent_id,
                service_id=service_id,
                note="Tenant not cached yet, config saved for future creation",
            )
            return aggregate

        try:
            result = await agent_manager.reload_agents_config(
                config, env, reload_trace_id=reload_trace_id
            )
            aggregate.applied += result.applied
            aggregate.deferred += result.deferred
            aggregate.failed.extend(result.failed)
        except Exception:
            logger.exception(
                "[TenantAgentPool] reload_tenant_config failed for key=%s", cache_key
            )
            aggregate.failed.append({"session": str(cache_key), "error": "tenant reload failed"})
        return aggregate

    async def _ensure_agent_manager(
            self,
            agent_id: str,
            service_id: str,
            workspace_key: str,
            *,
            config_base: Any = None,
            env_overrides: Any = None,
    ) -> Any:
        """确保 agent_id + service_id + workspace_key 对应的 AgentManager 已创建."""
        request_agent_id = agent_id
        request_service_id = service_id or "default"
        request_workspace_key = (workspace_key or "").strip() or "default"
        cache_key = self._build_cache_key(agent_id, service_id, request_workspace_key)
        lock = self._get_lock(cache_key)

        registry = TenantCatalogRegistry.get_instance()
        spec = registry.get(request_service_id, request_agent_id)
        resolved_config = config_base
        resolved_env = env_overrides
        if resolved_config is None and spec is not None:
            resolved_config = spec.config
        if resolved_env is None and spec is not None:
            resolved_env = materialize_sync_env(spec.env)
        # Gateway cold-start without catalog: tip bags (never cross-agent pool globals).
        if resolved_env is None:
            tip = effective_tip(request_service_id, request_agent_id)
            if tip:
                resolved_env = tip

        async with lock:
            agent_manager = await self._agent_wrappers.get(cache_key)
            if agent_manager is not None:
                return agent_manager

            logger.info(
                "[TenantAgentPool] 创建新 AgentManager 实例: agent_id=%s, service_id=%s, workspace_key=%s",
                agent_id,
                service_id,
                request_workspace_key,
            )

            try:
                # 个人版: service_{sid}/agent_{aid}/；企业版: workspace_{key}/
                agent_dir_path = get_multi_tenant_user_workspace_dir(
                    request_workspace_key,
                    service_id=request_service_id,
                    agent_id=request_agent_id,
                )

                # 租户目录懒创建时补种 AGENT/SOUL/IDENTITY/HEARTBEAT/USER/MEMORY.md
                # 等模板（prepare_workspace 只初始化默认租户；幂等，已存在跳过）。
                seed_tenant_agent_workspace(agent_dir_path)

                # 企业版：stable string instance id (legacy "aid_sid" form).
                agent_runtime = is_enterprise()
                manager_agent_id = (
                    f"{agent_id}_{service_id}" if agent_runtime else request_agent_id
                )

                from jiuwenswarm.server.runtime.agent_manager import AgentManager
                agent_manager = AgentManager(
                    agent_id=manager_agent_id,
                    service_id=request_service_id,
                    user_workspace_dir=agent_dir_path,
                    config_base=resolved_config,
                    env_overrides=resolved_env,
                    last_reload_trace_id=self._last_reload_trace_id,
                    env_agent_id=request_agent_id,
                    env_service_id=request_service_id,
                    workspace_key=request_workspace_key,
                )

                if resolved_config is not None or resolved_env:
                    log_agent_config_hot_reload(
                        logger,
                        reload_trace_id=self._last_reload_trace_id,
                        phase="cached_apply",
                        source="TenantAgentPool",
                        agent_id=agent_id,
                        service_id=service_id,
                        has_config=resolved_config is not None,
                    )

                await self._agent_wrappers.put(cache_key, agent_manager)

                # keys() 会触发过期淘汰和 cleanup，放在全局锁外，避免占住其它租户创建。
                active_keys = set(await self._agent_wrappers.keys())
                async with self._global_lock:
                    self._drop_stale_locks(active_keys)

                logger.info(
                    "[TenantAgentPool] AgentManager 实例创建完成: agent_id=%s, service_id=%s, workspace_key=%s path=%s",
                    agent_id,
                    service_id,
                    request_workspace_key,
                    agent_dir_path,
                )
                return agent_manager
            except Exception as e:
                logger.error("[TenantAgentPool] 创建 AgentManager 失败: %s", e)
                raise

    def _get_agent_manager_nowait(
            self,
            agent_id: str,
            service_id: str,
            workspace_key: str,
    ) -> Any | None:
        """同步获取 AgentManager 实例（不自动创建）.

        Reads the cache snapshot only. Waiting on ``self._agent_wrappers.get``
        from this method is unsafe: the cache lock belongs to the event loop the
        caller usually runs on, so a blocking wait there freezes every
        coroutine until the timeout fires.
        """
        cache_key = self._build_cache_key(agent_id, service_id, workspace_key)
        return self._agent_wrappers.get_nowait(cache_key)

    @staticmethod
    def _build_cache_key(
            agent_id: str,
            service_id: str | None,
            workspace_key: str | None = None,
    ) -> tuple[str, str | None, str]:
        """Tenant pool key as a tuple to avoid delimiter collisions."""
        wk = (workspace_key or "").strip() or "default"
        return (agent_id, service_id, wk)

    def _drop_stale_locks(self, active_keys: set[Hashable]) -> None:
        """回收缓存中已不存在、且当前无人持有的 per-key 锁。"""
        stale_keys = [key for key in self._locks if key not in active_keys]
        for stale_key in stale_keys:
            lock = self._locks.get(stale_key)
            if lock is not None and (
                lock.locked() or getattr(lock, "_waiters", None)
            ):
                continue
            self._locks.pop(stale_key, None)
            self._lock_loops.pop(stale_key, None)

    @staticmethod
    def _manager_is_working(agent_manager: Any) -> bool:
        """无法判断时按正在执行处理，避免把在途请求 cleanup 掉。"""
        checker = getattr(agent_manager, "is_working", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            logger.warning(
                "[TenantAgentPool] is_working failed; keep AgentManager",
                exc_info=True,
            )
            return True

    async def _on_agent_wrapper_evicted(self, cache_key: Hashable, agent_manager: Any) -> None:
        """容量 / TTL 自动淘汰。在途实例放回缓存；空闲实例清理但不停 cron。"""
        if self._manager_is_working(agent_manager):
            restored = await self._agent_wrappers.put_if_absent(cache_key, agent_manager)
            logger.info(
                "[TenantAgentPool] skip auto-evict, AgentManager is working: key=%s restored=%s",
                cache_key,
                restored,
            )
            return

        logger.info(
            "[TenantAgentPool] AgentManager auto-evicted from cache: key=%s",
            cache_key,
        )
        await self._dispose_evicted_manager(
            cache_key,
            agent_manager,
            stop_cron=False,
            release_locks=False,
        )

    async def _dispose_evicted_manager(
            self,
            cache_key: Hashable,
            agent_manager: Any,
            *,
            stop_cron: bool,
            release_locks: bool,
    ) -> None:
        """Cleanup an AgentManager already removed from the LRU cache.

        ``stop_cron`` / ``release_locks`` 仅用于租户下线。空闲淘汰保留调度器和
        仍可能被持有的 per-key 锁。
        """
        if agent_manager is not None:
            try:
                await agent_manager.cleanup()
            except Exception as exc:
                logger.warning(
                    "[TenantAgentPool] cleanup after evict failed for %s: %s",
                    cache_key,
                    exc,
                )

        if release_locks:
            self._locks.pop(cache_key, None)
            self._lock_loops.pop(cache_key, None)

        agent_id: str | None = None
        service_id: str | None = None
        workspace_key = "default"
        if isinstance(cache_key, tuple) and len(cache_key) >= 2:
            agent_id = str(cache_key[0]) if cache_key[0] is not None else None
            service_id = str(cache_key[1]) if cache_key[1] is not None else None
            if len(cache_key) >= 3 and cache_key[2]:
                workspace_key = str(cache_key[2])

        if not agent_id or not service_id:
            return

        try:
            from jiuwenswarm.agents.harness.common.plugins.rail_manager import RailManagerPool

            RailManagerPool.remove(service_id, agent_id, workspace_key)
        except Exception as exc:
            logger.warning(
                "[TenantAgentPool] RailManagerPool.remove failed for %s: %s",
                cache_key,
                exc,
            )

        try:
            from jiuwenswarm.agents.harness.common.tools.deepresearch_task_manager import (
                DeepResearchTaskManagerPool,
            )

            await DeepResearchTaskManagerPool.remove(
                service_id,
                agent_id,
                workspace_key,
            )
        except Exception as exc:
            logger.warning(
                "[TenantAgentPool] DeepResearchTaskManagerPool.remove failed for %s: %s",
                cache_key,
                exc,
            )

        if not stop_cron:
            return

        try:
            from jiuwenswarm.server.runtime.cron_local_runtime import AgentCronRegistry

            await AgentCronRegistry.remove(service_id, agent_id)
        except Exception as exc:
            logger.warning(
                "[TenantAgentPool] AgentCronRegistry.remove failed for %s: %s",
                cache_key,
                exc,
            )

    async def _evict_manager_cache(
            self, agent_id: str, service_id: str, workspace_key: str = "default",
    ) -> None:
        cache_key = self._build_cache_key(agent_id, service_id, workspace_key)
        # Explicit pop: no TTL refresh, no on_evict (dispose below owns cleanup).
        agent_manager = await self._agent_wrappers.pop(cache_key)
        await self._dispose_evicted_manager(
            cache_key,
            agent_manager,
            stop_cron=True,
            release_locks=True,
        )

    async def warmup_tenant(
        self,
        agent_id: str,
        service_id: str,
        *,
        channel_id: str = "officeclaw",
    ) -> dict[str, Any]:
        """Optional smoke create/destroy for a tenant."""
        warmup_session = "__warmup__"
        try:
            agent_manager = await self._ensure_agent_manager(agent_id, service_id, "default")
            await agent_manager.get_agent(
                channel_id=channel_id,
                mode="agent",
            )
            await agent_manager.cleanup_session_runtime(
                channel_id=channel_id, session_id=warmup_session,
            )
            return {"ok": True, "error": None}
        except Exception as exc:
            logger.exception(
                "[TenantAgentPool] warmup failed: agent_id=%s service_id=%s",
                agent_id,
                service_id,
            )
            return {"ok": False, "error": str(exc)}

    async def sync_agents_configs(self, params: dict) -> dict[str, Any]:
        """Apply sync_agents_configs catalog revision for one service_id."""
        async with self._sync_lock:
            validated = validate_sync_payload(params)
            revision = validated["revision"]
            service_id = validated["service_id"]
            agents_payload = validated["agents"]
            shared_env = validated.get("shared_env")
            if shared_env is not None:
                logger.info(
                    "[TenantAgentPool] sync_agents_configs shared_env keys=%d service_id=%s",
                    len(shared_env),
                    service_id,
                )

            registry = TenantCatalogRegistry.get_instance()

            if self._last_sync_revision.get(service_id) == revision:
                agent_ids = registry.list_ids(service_id=service_id)
                return {
                    "revision": revision,
                    "service_id": service_id,
                    "agents": [
                        build_agent_result(
                            AgentSyncResultItem(
                                agent_id=aid,
                                action="unchanged",
                                ok=True,
                                warmup={"ok": True, "error": None, "skipped": True},
                            )
                        )
                        for aid in agent_ids
                    ],
                }

            incoming_specs: dict[str, Any] = {}
            for entry in agents_payload:
                agent_id = entry["agent_id"]
                spec = build_agent_spec(
                    service_id=service_id,
                    agent_id=agent_id,
                    config=entry["config"],
                    env=entry["env"],
                    runtime=entry["runtime"],
                    revision=revision,
                )
                incoming_specs[agent_id] = spec

            current_ids = set(registry.list_ids(service_id=service_id))
            incoming_ids = set(incoming_specs)
            removed_ids = current_ids - incoming_ids
            added_ids = incoming_ids - current_ids

            results: list[dict[str, Any]] = []
            all_ok = True

            for agent_id in sorted(removed_ids):
                try:
                    registry.remove(service_id, agent_id)
                    clear_agent_env_ns(service_id, agent_id)
                    await self._evict_manager_cache(agent_id, service_id)
                    results.append(
                        build_agent_result(
                            AgentSyncResultItem(
                                agent_id=agent_id,
                                action="removed",
                                ok=True,
                            )
                        )
                    )
                except Exception as exc:
                    all_ok = False
                    results.append(
                        build_agent_result(
                            AgentSyncResultItem(
                                agent_id=agent_id,
                                action="removed",
                                ok=False,
                                error=str(exc),
                            )
                        )
                    )

            async def _sync_one_agent(
                agent_id: str, spec: Any, action: str,
            ) -> dict[str, Any]:
                materialized_env = materialize_sync_env(spec.env)
                agent_ok = True
                agent_error: str | None = None
                reload_payload: dict[str, Any] | None = None
                warmup_payload: dict[str, Any] | None = None

                try:
                    replace_active_env(
                        materialized_env,
                        service_id=service_id,
                        agent_id=agent_id,
                        clear_staged=True,
                    )
                    agent_manager = await self._ensure_agent_manager(
                        agent_id,
                        service_id,
                        "default",
                        config_base=spec.config,
                        env_overrides=materialized_env,
                    )
                    reload_result = await agent_manager.apply_sync_config(
                        spec.config,
                        materialized_env,
                    )
                    apply_process_baseline_gaps(
                        service_id,
                        agent_id,
                        reserved_keys={str(k) for k in spec.env},
                    )
                    agent_manager._latest_env_overrides = dict(
                        effective_tip(service_id, agent_id)
                    )
                    reload_payload = {
                        "applied": reload_result.applied,
                        "deferred": reload_result.deferred,
                        "failed": reload_result.failed,
                    }
                    if reload_result.failed:
                        agent_ok = False
                        agent_error = "reload failed for one or more sessions"
                    warmup_payload = {"ok": True, "error": None, "skipped": True}
                    if agent_ok:
                        registry.upsert(spec)
                except Exception as exc:
                    logger.exception(
                        "[TenantAgentPool] sync agent failed: service_id=%s agent_id=%s",
                        service_id,
                        agent_id,
                    )
                    agent_ok = False
                    agent_error = str(exc)

                if not agent_ok:
                    if action == "added":
                        try:
                            await self._evict_manager_cache(agent_id, service_id)
                        except Exception:
                            logger.debug(
                                "[TenantAgentPool] evict after failed add skipped: "
                                "service_id=%s agent_id=%s",
                                service_id,
                                agent_id,
                                exc_info=True,
                            )
                return build_agent_result(
                    AgentSyncResultItem(
                        agent_id=agent_id,
                        action=action,
                        ok=agent_ok,
                        error=agent_error,
                        warmup=warmup_payload,
                        reload=reload_payload,
                    )
                )

            incoming_task_keys: list[tuple[str, str]] = []
            for agent_id in sorted(incoming_ids):
                spec = incoming_specs[agent_id]
                existing = registry.get(service_id, agent_id)
                if agent_id in added_ids:
                    action = "added"
                elif existing is not None and existing.content_hash == spec.content_hash:
                    action = "unchanged"
                else:
                    action = "updated"
                incoming_task_keys.append((agent_id, action))

            gather_coros = [
                _sync_one_agent(aid, incoming_specs[aid], action)
                for aid, action in incoming_task_keys
                if action != "unchanged"
            ]
            gather_results = await asyncio.gather(*gather_coros, return_exceptions=True)

            gather_idx = 0
            for agent_id, action in incoming_task_keys:
                if action == "unchanged":
                    results.append(
                        build_agent_result(
                            AgentSyncResultItem(
                                agent_id=agent_id,
                                action=action,
                                ok=True,
                                warmup={"ok": True, "error": None, "skipped": True},
                            )
                        )
                    )
                    continue

                raw = gather_results[gather_idx]
                gather_idx += 1
                if isinstance(raw, BaseException):
                    all_ok = False
                    results.append(
                        build_agent_result(
                            AgentSyncResultItem(
                                agent_id=agent_id,
                                action=action,
                                ok=False,
                                error=str(raw),
                            )
                        )
                    )
                else:
                    if not raw.get("ok", True):
                        all_ok = False
                    results.append(raw)

            if all_ok:
                self._last_sync_revision[service_id] = revision

            return {
                "revision": revision,
                "service_id": service_id,
                "agents": results,
            }

    # Web control-plane evolution RPCs that still construct a full agent (LLM client).
    _LLM_CONTROL_EVOLUTION_METHODS: frozenset[str] = frozenset(
        {
            "skills.evolution.rebuild",
            "skills.evolution.status",
            "skills.evolution.get",
            "skills.evolution.save",
        }
    )
    _DISK_ONLY_EVOLUTION_METHODS: frozenset[str] = frozenset(
        {
            "skills.evolution.archives",
            "skills.evolution.rollback",
        }
    )
    _PREFERRED_CONTROL_AGENT_IDS: tuple[str, ...] = ("office", "jiuwenclaw", "assistant")

    @staticmethod
    def _tip_has_api_base(service_id: str, agent_id: str) -> bool:
        tip = effective_tip(service_id, agent_id) or {}
        return bool(str(tip.get("API_BASE") or "").strip())

    @classmethod
    def resolve_control_rpc_tenant(
        cls,
        request: AgentRequest,
        agent_id: str,
        service_id: str,
    ) -> tuple[str, str]:
        """Remap web evolution RPCs off default tip when it lacks API_BASE."""
        if agent_id != "default" or service_id != "default":
            return agent_id, service_id
        if getattr(request, "channel_id", None) != "web":
            return agent_id, service_id
        req_method = getattr(request, "req_method", None)
        method = getattr(req_method, "value", req_method)
        if not isinstance(method, str) or method not in cls._LLM_CONTROL_EVOLUTION_METHODS:
            return agent_id, service_id
        if cls._tip_has_api_base(service_id, agent_id):
            return agent_id, service_id

        tip = effective_tip(service_id, agent_id) or {}
        desired_model = str(tip.get("MODEL_NAME") or "").strip()
        registry = TenantCatalogRegistry.get_instance()
        catalog_ids = list(registry.list_ids(service_id=service_id))

        candidates: list[str] = []
        for preferred in cls._PREFERRED_CONTROL_AGENT_IDS:
            if preferred in catalog_ids and preferred not in candidates:
                candidates.append(preferred)
        if desired_model:
            for cid in catalog_ids:
                if cid in candidates:
                    continue
                other = effective_tip(service_id, cid) or {}
                if str(other.get("MODEL_NAME") or "").strip() == desired_model:
                    candidates.append(cid)
        for cid in catalog_ids:
            if cid not in candidates:
                candidates.append(cid)

        for cid in candidates:
            if cls._tip_has_api_base(service_id, cid):
                logger.info(
                    "[TenantAgentPool] remapped control RPC tenant default/default -> %s/%s "
                    "(method=%s reason=missing_API_BASE)",
                    service_id,
                    cid,
                    method,
                )
                return cid, service_id
        return agent_id, service_id

    @staticmethod
    def require_officeclaw_agent(request: AgentRequest) -> AgentResponse | None:
        """Allow legacy default/default; require catalog membership for named tenants."""
        if request.channel_id != "officeclaw":
            return None

        raw_agent = getattr(request, "agent_id", None)
        raw_service = getattr(request, "service_id", None)
        try:
            agent_id = normalize_env_ns_id(
                str(raw_agent).strip() if raw_agent is not None else "",
                default="default",
            )
            service_id = normalize_env_ns_id(
                str(raw_service).strip() if raw_service is not None else "",
                default="default",
            )
        except EnvNsIdError as exc:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "invalid_tenant_id"},
            )

        if agent_id == "default" and service_id == "default":
            return None

        registry = TenantCatalogRegistry.get_instance()
        if not registry.contains(service_id, agent_id):
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "error": f"tenant not registered: service_id={service_id!r} agent_id={agent_id!r}",
                    "code": "tenant_not_registered",
                },
            )
        return None

    async def _refresh_agent_manager_cache(
            self,
            cache_key: Hashable,
            agent_manager: Any,
    ) -> None:
        """请求结束后刷新 LRU 时间戳，避免长任务执行期间 AgentManager 被 TTL 淘汰."""
        if agent_manager is None:
            return
        try:
            refreshed = await self._agent_wrappers.touch_if_same(cache_key, agent_manager)
            if not refreshed:
                logger.debug(
                    "[TenantAgentPool] skip cache refresh for key=%s: entry replaced or expired",
                    cache_key,
                )
        except Exception:
            logger.exception(
                "[TenantAgentPool] failed to refresh AgentManager cache for key=%s",
                cache_key,
            )

    def find_agent_for_session_nowait(self, session_id: str) -> Any | None:
        """Scan every cached tenant manager for the agent that owns ``session_id``."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        for manager in self.iter_agent_managers_nowait():
            find = getattr(manager, "find_agent_for_session_nowait", None)
            if not callable(find):
                continue
            try:
                agent = find(sid)
            except Exception:
                logger.exception(
                    "[TenantAgentPool] session owner scan failed session_id=%s",
                    sid,
                )
                continue
            if agent is not None:
                return agent
        return None

    def find_agent_for_interrupt_resume_nowait(self, session_id: str) -> Any | None:
        """Cross-tenant: the agent that still holds this pause, not any old owner."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        best: Any = None
        best_rank: tuple[int, float] | None = None
        for manager in self.iter_agent_managers_nowait():
            scan = getattr(manager, "iter_interrupt_resume_candidates_nowait", None)
            if not callable(scan):
                continue
            try:
                candidates = scan(sid)
            except Exception:
                logger.exception(
                    "[TenantAgentPool] interrupt resume scan failed session_id=%s",
                    sid,
                )
                continue
            for rank, agent in candidates:
                if best_rank is None or rank > best_rank:
                    best_rank = rank
                    best = agent
        return best

    @staticmethod
    def _is_cron_session_request(request: AgentRequest) -> bool:
        """Whether this request targets a cron_* execution session."""
        return str(getattr(request, "session_id", "") or "").strip().startswith("cron_")

    _INTERRUPT_RESUME_SOURCES = frozenset(
        {"permission_interrupt", "confirm_interrupt", "ask_user_interrupt"}
    )

    @staticmethod
    def _is_interrupt_resume_request(request: AgentRequest) -> bool:
        """HITL / permission resume — not a plain follow-up chat.send."""
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        source = str(params.get("source") or "").strip()
        if source not in TenantAgentPool._INTERRUPT_RESUME_SOURCES:
            return False
        if not isinstance(params.get("answers"), list):
            return False
        return bool(str(params.get("request_id") or "").strip())

    @classmethod
    def is_cron_or_interrupt_resume(cls, request: AgentRequest) -> bool:
        """These requests must use normal session routing without speculative startup."""
        return cls._is_cron_session_request(request) or cls._is_interrupt_resume_request(request)

    @staticmethod
    def _is_cron_permission_resume(request: AgentRequest) -> bool:
        """Legacy helper: cron_* + permission_interrupt (prefer interrupt-resume)."""
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        return (
            TenantAgentPool._is_cron_session_request(request)
            and str(params.get("source") or "") == "permission_interrupt"
        )

    @staticmethod
    async def _cron_resume_session_allowed(request: AgentRequest, session_id: str) -> bool:
        """Cross-tenant cron_* reuse must still pass session ownership (fail-closed)."""
        try:
            from jiuwenswarm.gateway.routing.session_index import is_remote_storage
        except Exception:  # noqa: BLE001
            return False
        if not is_remote_storage():
            return True
        sid = str(session_id or "").strip()
        if not sid:
            return False
        uid = str(getattr(request, "user_id", None) or "").strip() or "guest"
        params = request.params if isinstance(getattr(request, "params", None), dict) else {}
        meta = getattr(request, "metadata", None)
        meta_dict = meta if isinstance(meta, dict) else {}
        group_id = (
            str(meta_dict.get("group_id") or params.get("group_id") or "").strip() or None
        )
        bot_id = str(meta_dict.get("bot_id") or params.get("bot_id") or "").strip() or None
        try:
            from jiuwenswarm.channels.web.history_store.api import get_session_detail_sync

            detail = await asyncio.to_thread(
                get_session_detail_sync,
                sid,
                user=uid,
                group_id=group_id,
                bot_id=bot_id,
            )
        except Exception:  # noqa: BLE001
            logger.exception(
                "[TenantAgentPool] cron session ownership check failed session_id=%s",
                sid,
            )
            return False
        return detail is not None

    _CRON_RESUME_FORBIDDEN_TEXT = (
        "无权操作该定时任务会话，或会话不属于当前用户。"
    )

    async def process_message(self, request: AgentRequest) -> AgentResponse:
        """处理非流式请求."""
        guard = self.require_officeclaw_agent(request)
        if guard is not None:
            return guard
        # Scheme A: 仅审批/HITL 续跑跨租户找回挂着 interrupt 的 Agent；
        # 普通 cron_* 续聊走本租户 web channel，不强制绑回 __cron__。
        if self._is_interrupt_resume_request(request):
            sid = str(request.session_id or "")
            owned = self.find_agent_for_interrupt_resume_nowait(sid)
            if owned is not None:
                if self._is_cron_session_request(request) and (
                    not await self._cron_resume_session_allowed(request, sid)
                ):
                    logger.warning(
                        "[TenantAgentPool] interrupt resume denied by ownership: "
                        "session_id=%s user_id=%s",
                        sid,
                        getattr(request, "user_id", None),
                    )
                    return AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload={
                            "event_type": "chat.error",
                            "error": self._CRON_RESUME_FORBIDDEN_TEXT,
                            "code": "FORBIDDEN",
                        },
                        metadata=getattr(request, "metadata", None),
                    )
                logger.info(
                    "[TenantAgentPool] interrupt resume reuse cross-tenant owner: "
                    "session_id=%s source=%s",
                    request.session_id,
                    (request.params or {}).get("source")
                    if isinstance(request.params, dict)
                    else None,
                )
                bind_request_to_session_owner(request, owned)
                return await owned.process_message(request)
        agent_id, service_id, workspace_key = self.extract_ids(request)
        await self.wait_for_session_prewarm(request.session_id)
        agent_id, service_id = self.resolve_control_rpc_tenant(request, agent_id, service_id)
        cache_key = self._build_cache_key(agent_id, service_id, workspace_key)
        agent_manager = await self._ensure_agent_manager(agent_id, service_id, workspace_key)
        try:
            return await agent_manager.process_message(request)
        finally:
            await self._refresh_agent_manager_cache(cache_key, agent_manager)

    _session_prewarm_tasks: ClassVar[dict[str, asyncio.Task[None]]] = {}
    SESSION_PREPARE_MAX_QUEUED: ClassVar[int] = 8
    SESSION_PREPARE_BUILD_WAIT_SEC: ClassVar[float] = 60.0
    _session_prepare_queue: ClassVar[dict[str, Callable[[], bool]]] = {}
    _session_prepare_worker: ClassVar[asyncio.Task[None] | None] = None

    async def wait_for_session_prewarm(self, session_id: str | None) -> None:
        """Wait for a session.create background prewarm before chat routing.

        The prewarm task owns the first ``get_agent``/``prepare_session`` for
        this session.  A chat that arrives while it is still running must join
        that task instead of racing another adapter creation.  Failures are
        already contained inside the prewarm task; chat then proceeds through
        the normal get_agent path.
        """
        sid = str(session_id or "").strip()
        if not sid:
            return
        # 还在排队的 session.prepare 直接移出：请求现在就建，不等它轮到。
        if TenantAgentPool._session_prepare_queue.pop(sid, None) is not None:
            session_prepare_tracker.mark(sid, "dropped")
            logger.info("[PERF] session prepare dropped from queue by request: session_id=%s", sid)
        # A session.create prewarm for the same session may already be running; still join it.
        task = self._session_prewarm_tasks.get(sid)
        if task is None or task.done():
            return
        started = time.monotonic()
        # ``asyncio.wait`` joins without propagating the prewarm task's
        # exception.  Cancellation of the waiting chat request still propagates.
        emit_timing("prewarm_wait_start", session_id=sid)
        await asyncio.wait({task})
        emit_timing("prewarm_wait_end", session_id=sid)
        session_prepare_tracker.mark_joined(sid, (time.monotonic() - started) * 1000)

    async def prewarm_session_in_background(
        self,
        *,
        request: AgentRequest,
        session_id: str | None,
        channel_id: str = "",
        mode: str = "agent",
        adapter_mode: str | None = None,
        project_dir: str | None = None,
    ) -> None:
        """[PERF 优化③] session.create 成功后后台预热该会话(租户池路径)。

        企业版 warm pool 因预热路径缺请求身份而被强制关闭(见
        agent_warm_pool.prewarm_enabled_by_env),每个新会话首条 chat 仍全额
        支付 agent 构建 + prepare_session(实测 ~10s)。本方法在 create 上下文
        (身份齐全)中按 process_message_stream 同款租户推导,后台完成同一套
        构建:**不含 LLM 轮次、不写对话历史**。get_agent 按 key 双检锁,与首条
        chat 并发安全(最坏退化为基线时延)。
        env ``JIUWENSWARM_SESSION_CREATE_PREWARM=0`` 可关闭。
        """
        if str(
            os.environ.get("JIUWENSWARM_SESSION_CREATE_PREWARM", "1")
        ).strip().lower() in {"0", "false", "no", "off"}:
            return
        if not session_id:
            return
        self._schedule_session_prewarm(
            request=request,
            session_id=str(session_id),
            channel_id=channel_id,
            mode=mode,
            adapter_mode=adapter_mode,
            project_dir=project_dir,
        )

    @staticmethod
    def session_prepare_enabled() -> bool:
        """``JIUWENSWARM_SESSION_PREPARE=0`` turns session.prepare into a no-op."""
        raw = os.environ.get("JIUWENSWARM_SESSION_PREPARE", "1")
        return str(raw).strip().lower() not in {"0", "false", "no", "off"}

    def session_prewarm_running(self, session_id: str | None) -> bool:
        task = self._session_prewarm_tasks.get(str(session_id or "").strip())
        return task is not None and not task.done()

    def prepare_session_in_background(
        self,
        *,
        request: AgentRequest,
        mode: str,
        adapter_mode: str,
        project_dir: str | None,
        before_build: Callable[[], Awaitable[None]] | None = None,
    ) -> str:
        """Queue a session.prepare build; returns scheduled / already_running / queue_full."""
        # 与 session.create 预热不同：请求身份（thread id、租户上下文）会带到会话实例，和对话建出来的一致。
        sid = str(request.session_id or "").strip()
        queue = TenantAgentPool._session_prepare_queue
        if self.session_prewarm_running(sid) or sid in queue:
            return "already_running"
        if len(queue) >= self.SESSION_PREPARE_MAX_QUEUED:
            session_prepare_tracker.mark(sid, "queue_full")
            logger.info("[PERF] session prepare queue full: session_id=%s queued=%d", sid, len(queue))
            return "queue_full"
        session_prepare_tracker.mark(sid, "queued")
        queue[sid] = partial(
            self._schedule_session_prewarm,
            request=request,
            session_id=sid,
            channel_id=request.channel_id or "default",
            mode=mode,
            adapter_mode=adapter_mode,
            project_dir=project_dir,
            session_request=request,
            before_build=before_build,
            source="session.prepare",
        )
        worker = TenantAgentPool._session_prepare_worker
        if worker is None or worker.done():
            TenantAgentPool._session_prepare_worker = asyncio.create_task(
                self._drain_session_prepare_queue(), name="session-prepare-worker",
            )
        return "scheduled"

    async def _drain_session_prepare_queue(self) -> None:
        queue = TenantAgentPool._session_prepare_queue
        try:
            while queue:
                sid = next(iter(queue))
                start = queue.pop(sid)
                # False: a session.create prewarm took this session meanwhile.
                if not start():
                    continue
                task = self._session_prewarm_tasks.get(sid)
                if task is None:
                    continue
                # 只限 worker 等多久，不取消构建：一个卡住的构建不能让后面的准备永远轮不到。
                _, pending = await asyncio.wait({task}, timeout=self.SESSION_PREPARE_BUILD_WAIT_SEC)
                if pending:
                    logger.warning(
                        "[PERF] session prepare build still running after %.0fs, starting next: session_id=%s",
                        self.SESSION_PREPARE_BUILD_WAIT_SEC,
                        sid,
                    )
        finally:
            if TenantAgentPool._session_prepare_worker is asyncio.current_task():
                TenantAgentPool._session_prepare_worker = None

    def _schedule_session_prewarm(
        self,
        *,
        request: AgentRequest,
        session_id: str,
        channel_id: str,
        mode: str,
        adapter_mode: str | None,
        project_dir: str | None,
        session_request: AgentRequest | None = None,
        before_build: Callable[[], Awaitable[None]] | None = None,
        source: str = "session.create",
    ) -> bool:
        sid = session_id
        if not sid:
            return False
        if self.session_prewarm_running(sid):
            logger.debug(
                "[PERF] session prewarm already running: session_id=%s",
                sid,
            )
            return False
        tracked = session_request is not None

        async def _run() -> None:
            started = time.monotonic()
            if tracked and not session_prepare_tracker.advance(sid, "building"):
                logger.info("[PERF] session prepare skipped, chat came first: session_id=%s", sid)
                return
            try:
                if before_build is not None:
                    await before_build()
                agent_id, service_id, workspace_key = self.extract_ids(request)
                agent_id, service_id = self.resolve_control_rpc_tenant(
                    request, agent_id, service_id
                )
                manager = await self.get_agent_manager(
                    agent_id, service_id, workspace_key
                )
                selected_adapter_mode = adapter_mode or (
                    "code" if str(mode).startswith("code") else "agent"
                )
                agent = await manager.get_agent(
                    channel_id=channel_id or "default",
                    mode=selected_adapter_mode,
                    project_dir=project_dir,
                    sub_mode=None,
                    request=request,
                )
                if agent is None:
                    if tracked:
                        session_prepare_tracker.mark(sid, "failed")
                    return
                prepare_kwargs: dict[str, Any] = {}
                if session_request is not None:
                    prepare_kwargs["request"] = session_request
                await agent.prepare_session(
                    session_id=sid,
                    channel_id=channel_id or "default",
                    mode=mode,
                    adapter_mode=selected_adapter_mode,
                    project_dir=project_dir,
                    **prepare_kwargs,
                )
                if tracked:
                    session_prepare_tracker.advance(sid, "ready")
                logger.info(
                    "[PERF] session prewarm completed: session_id=%s source=%s "
                    "duration_ms=%.0f",
                    sid,
                    source,
                    (time.monotonic() - started) * 1000,
                )
            except Exception as exc:  # noqa: BLE001 - 预热失败不阻塞业务
                # 注:CancelledError 为 BaseException(py3.8+),不会被此处捕获,自然穿透
                if tracked:
                    session_prepare_tracker.mark(sid, "failed")
                logger.warning(
                    "[PERF] session prewarm failed: session_id=%s source=%s error=%s",
                    sid,
                    source,
                    exc,
                )

        try:
            task = asyncio.create_task(_run(), name=f"session-prewarm-{sid}")
        except RuntimeError:  # 无运行 loop(理论不可达)静默放弃
            return False
        self._session_prewarm_tasks[sid] = task

        def _discard_session_prewarm(
            completed: asyncio.Task[None], *, key: str = sid,
        ) -> None:
            if self._session_prewarm_tasks.get(key) is completed:
                self._session_prewarm_tasks.pop(key, None)

        task.add_done_callback(_discard_session_prewarm)
        return True

    async def process_message_stream(
            self, request: AgentRequest
    ):
        """处理流式请求."""
        guard = self.require_officeclaw_agent(request)
        if guard is not None:
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": guard.payload.get("error") if guard.payload else "officeclaw guard failed",
                    "code": guard.payload.get("code") if guard.payload else None,
                },
                is_complete=True,
            )
            return
        # Scheme A: 审批/HITL 才跨租户找回挂 pause 的实例；普通续聊走本租户。
        # 找回后仍须校验会话归属，防止仅凭 session_id 操作他人任务。
        if self._is_interrupt_resume_request(request):
            sid = str(request.session_id or "")
            owned = self.find_agent_for_interrupt_resume_nowait(sid)
            if owned is not None:
                if self._is_cron_session_request(request) and (
                    not await self._cron_resume_session_allowed(request, sid)
                ):
                    logger.warning(
                        "[TenantAgentPool] interrupt resume denied by ownership: "
                        "session_id=%s user_id=%s",
                        sid,
                        getattr(request, "user_id", None),
                    )
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "chat.error",
                            "error": self._CRON_RESUME_FORBIDDEN_TEXT,
                            "code": "FORBIDDEN",
                        },
                        is_complete=True,
                    )
                    return
                logger.info(
                    "[TenantAgentPool] interrupt resume reuse cross-tenant owner: "
                    "session_id=%s source=%s",
                    request.session_id,
                    (request.params or {}).get("source")
                    if isinstance(request.params, dict)
                    else None,
                )
                bind_request_to_session_owner(request, owned)
                async for chunk in owned.process_message_stream(request):
                    yield chunk
                return
            if self._is_cron_session_request(request):
                logger.warning(
                    "[TenantAgentPool] interrupt resume has no cross-tenant owner: "
                    "session_id=%s",
                    request.session_id,
                )
        agent_id, service_id, workspace_key = self.extract_ids(request)
        await self.wait_for_session_prewarm(request.session_id)
        agent_id, service_id = self.resolve_control_rpc_tenant(request, agent_id, service_id)
        cache_key = self._build_cache_key(agent_id, service_id, workspace_key)
        agent_manager = await self._ensure_agent_manager(agent_id, service_id, workspace_key)
        try:
            async for chunk in agent_manager.process_message_stream(request):
                yield chunk
        finally:
            await self._refresh_agent_manager_cache(cache_key, agent_manager)

    @staticmethod
    def normalize_tenant_id(
        value: str | None,
        *,
        default: str = "default",
    ) -> str:
        if value is None:
            return default
        stripped = str(value).strip()
        if not stripped:
            return default
        return normalize_env_ns_id(stripped, default=default)

    @staticmethod
    def extract_ids(request: AgentRequest) -> tuple[str, str, str]:
        """从请求中提取 agent_id、service_id 与 workspace_key."""
        agent_id = getattr(request, "agent_id", None)
        service_id = getattr(request, "service_id", None)
        workspace_key = getattr(request, "workspace_key", None)

        if request.channel_id == "acp":
            return "acp", "global_acp", "workspace_acp"

        if request.channel_id == "officeclaw":
            aid = TenantAgentPool.normalize_tenant_id(agent_id)
            sid = TenantAgentPool.normalize_tenant_id(service_id)
            wk = TenantAgentPool.normalize_tenant_id(workspace_key, default="default")
            return aid, sid, wk

        agent_id = TenantAgentPool.normalize_tenant_id(agent_id)
        service_id = TenantAgentPool.normalize_tenant_id(service_id)
        workspace_key = TenantAgentPool.normalize_tenant_id(workspace_key, default="default")
        return agent_id, service_id, workspace_key

    async def reload_agent_config(
            self,
            agent_id: str,
            config_base: Any = None,
            env_overrides: dict | None = None,
            *,
            service_id: str | None = None,
    ) -> None:
        """重新加载指定租户的 Agent 配置."""
        aid = self.normalize_tenant_id(agent_id)
        if aid == "acp":
            sid = "global_acp"
            workspace_key = "workspace_acp"
        else:
            sid = self.normalize_tenant_id(service_id)
            workspace_key = "default"
        agent_manager = await self._ensure_agent_manager(aid, sid, workspace_key)
        channel_id = "acp" if aid == "acp" else "default"
        await agent_manager.reload_agent_config(
            channel_id=channel_id,
            config_base=config_base,
            env_overrides=env_overrides
        )

    async def get_agent_count(self) -> int:
        """获取当前活跃的 AgentManager 实例数量."""
        return self._agent_wrappers.__len__()

    async def get_agent_manager(
            self, agent_id: str, service_id: str, workspace_key: str = "default"
    ) -> Any:
        """获取指定租户的 AgentManager 实例."""
        return await self._ensure_agent_manager(agent_id, service_id, workspace_key)

    async def get_cached_agent_manager(
            self, agent_id: str, service_id: str, workspace_key: str = "default"
    ) -> Any | None:
        """Read an existing manager asynchronously, without creating one.

        Control handlers run on the cache's event loop and must await the read;
        synchronously waiting for a future on that loop prevents it completing.
        """
        cache_key = self._build_cache_key(agent_id, service_id, workspace_key)
        return await self._agent_wrappers.get(cache_key)

    def get_agent_manager_nowait(
            self, agent_id: str, service_id: str, workspace_key: str = "default"
    ) -> Any | None:
        """同步获取 AgentManager 实例（不自动创建）."""
        return self._get_agent_manager_nowait(agent_id, service_id, workspace_key)

    def iter_agent_managers_nowait(self) -> list[Any]:
        """Return cached ``AgentManager`` instances without creating new ones."""
        return filter_cached_agent_managers(self._agent_wrappers.snapshot_values_nowait())

    def collect_runtime_tools_catalog_nowait(self) -> dict[str, dict[str, str]]:
        """Union tool catalogs from all initialized JiuWenSwarm instances."""
        from jiuwenswarm.server.runtime.tool_catalog import collect_tools_catalog_from_swarms

        swarms: list[Any] = []
        for manager in self.iter_agent_managers_nowait():
            iterator = getattr(manager, "iter_jiuwenswarm_instances", None)
            if callable(iterator):
                swarms.extend(iterator())
        return collect_tools_catalog_from_swarms(swarms)
