"""从 Gateway DB 按实例 Agent 资源加载企业级生效配置。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from agent_gateway.common.request_identity import read_agent_identity

from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.utils import logger

from . import db_queries
from .agent_credentials import MANAGED_CLIENTS, select_agent_credentials
from .schemas import (
    ADVANCED_CONFIG_ENTITY_TABLE,
    ADVANCED_CONFIG_SLOT,
    DEFAULT_AGENT_LOAD_SLOTS,
    EXECUTION_GUARD_ENTITY_TABLE,
    EXECUTION_GUARD_SLOT,
    MODEL_SLOT_KEYS,
    REACT_ENTITY_TABLE,
    REACT_SLOT,
    SOURCE_CONFIG_ENTITY_TABLE,
    SOURCE_CONFIG_SLOT,
    SLOT_ENTITY_TABLE,
    EffectiveEnterpriseConfig,
    RoutingContext,
    TemplateRefSlot,
    normalize_template_ref,
)


def routing_context_from_request(request: AgentRequest | Any) -> RoutingContext:
    """从顶层 ``user_id`` + ``metadata.routing`` 解析路由上下文。"""
    from jiuwenswarm.common.request_identity import web_routing_identity

    meta = getattr(request, "metadata", None)
    identity = web_routing_identity(meta if isinstance(meta, dict) else None)
    return RoutingContext(
        group_id=str(identity.get("group_id") or "").strip(),
        bot_id=str(identity.get("bot_id") or "").strip(),
        user_id=str(identity.get("user_id") or "").strip(),
    )


def _apply_slot_entities(
    result: EffectiveEnterpriseConfig,
    slot: str,
    entities: list[dict[str, Any]],
) -> None:
    if slot in {s.value for s in MODEL_SLOT_KEYS}:
        result.models[slot] = entities
    elif slot == TemplateRefSlot.EMBEDDING_MODEL:
        result.embedding = entities
    elif slot == TemplateRefSlot.SKILL_PREBUILT:
        result.skill_prebuilt = entities
    elif slot == TemplateRefSlot.EXTENSION_CONFIG:
        result.extension_config = entities
    elif slot == SOURCE_CONFIG_SLOT:
        result.source_config = entities
    elif slot == TemplateRefSlot.MCP:
        result.mcp = entities
    elif slot == TemplateRefSlot.PERMISSIONS:
        result.permissions = entities
    elif slot == REACT_SLOT:
        result.react = entities
    elif slot == EXECUTION_GUARD_SLOT:
        result.execution_guard = entities
    elif slot == ADVANCED_CONFIG_SLOT:
        result.advanced_config = entities
    elif slot == TemplateRefSlot.A2A_ACCESS_POLICY:
        result.a2a_access_policy = entities


def _any_requested_slot_loaded(
    result: EffectiveEnterpriseConfig,
    load_slots: frozenset[str],
) -> bool:
    for slot in load_slots:
        if slot in {s.value for s in MODEL_SLOT_KEYS} and result.models.get(slot):
            return True
        if slot == TemplateRefSlot.EMBEDDING_MODEL and result.embedding:
            return True
        if slot == TemplateRefSlot.SKILL_PREBUILT and result.skill_prebuilt:
            return True
        if slot == TemplateRefSlot.EXTENSION_CONFIG and result.extension_config:
            return True
        if slot == SOURCE_CONFIG_SLOT and result.source_config is not None:
            return True
        if slot == TemplateRefSlot.MCP and result.mcp is not None:
            return True
        if slot == TemplateRefSlot.PERMISSIONS and result.permissions:
            return True
        if slot == REACT_SLOT and result.react is not None:
            return True
        if slot == EXECUTION_GUARD_SLOT and result.execution_guard is not None:
            return True
        if slot == ADVANCED_CONFIG_SLOT and result.advanced_config is not None:
            return True
        if (
            slot == TemplateRefSlot.A2A_ACCESS_POLICY
            and result.a2a_access_policy is not None
        ):
            return True
    return False


@dataclass
class _CacheEntry:
    value: Any
    fetched_at: float


# 库里没有这一行时也要记住。不能用 None：现有缓存把 None 当成「还没查过」。
_ROW_ABSENT = object()


class _TtlSingleFlightCache:
    """简单进程级 TTL + 单飞缓存（按 key）。"""

    def __init__(self, ttl_seconds: float = 3600.0) -> None:
        self._ttl = ttl_seconds
        self._entries: dict[str, _CacheEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._meta_lock: asyncio.Lock | None = None
        self._ops_since_purge = 0
        self._generation = 0

    def invalidate(self) -> None:
        self._generation += 1
        self._entries.clear()
        self._locks.clear()

    def invalidate_key(self, key: str) -> None:
        self._entries.pop(key, None)

    def _purge_expired(self) -> None:
        """丢掉过期条目，避免 TTL 失效后条目长期占内存。"""
        now = time.monotonic()
        expired = [
            key
            for key, entry in self._entries.items()
            if now - entry.fetched_at > self._ttl
        ]
        for key in expired:
            self._entries.pop(key, None)

    def _maybe_purge(self) -> None:
        self._ops_since_purge += 1
        if self._ops_since_purge < 32:
            return
        self._ops_since_purge = 0
        self._purge_expired()

    async def _lock_for(self, key: str) -> asyncio.Lock:
        if self._meta_lock is None:
            self._meta_lock = asyncio.Lock()
        async with self._meta_lock:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            return lock

    def _fresh(self, key: str) -> Any | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if time.monotonic() - entry.fetched_at > self._ttl:
            self._entries.pop(key, None)
            return None
        return entry.value

    async def get_or_fetch(self, key: str, fetcher) -> Any:
        self._maybe_purge()
        hit = self._fresh(key)
        if hit is not None:
            return hit
        generation = self._generation
        lock = await self._lock_for(key)
        async with lock:
            hit = self._fresh(key)
            if hit is not None:
                return hit
            value = await fetcher()
            # invalidate 期间的回填不得写回，否则 reload 仍读到旧行。
            if generation == self._generation:
                self._entries[key] = _CacheEntry(
                    value=value, fetched_at=time.monotonic()
                )
            return value


class TemplateEntityCache:
    """进程级模板实体缓存：按 (表, template_id) + 单飞补齐 + TTL。"""

    def __init__(self, ttl_seconds: float = 3600.0) -> None:
        self._ttl = ttl_seconds
        self._entries: dict[tuple[str, str], _CacheEntry] = {}
        self._table_locks: dict[str, asyncio.Lock] = {}
        self._meta_lock: asyncio.Lock | None = None
        self._ops_since_purge = 0
        self._generation = 0

    def invalidate(self) -> None:
        self._generation += 1
        self._entries.clear()
        self._table_locks.clear()
        logger.info("[AgentPerf] template entity cache invalidated")

    def _purge_expired(self) -> None:
        now = time.monotonic()
        expired = [
            key
            for key, entry in self._entries.items()
            if now - entry.fetched_at > self._ttl
        ]
        for key in expired:
            self._entries.pop(key, None)

    def _maybe_purge(self) -> None:
        self._ops_since_purge += 1
        if self._ops_since_purge < 32:
            return
        self._ops_since_purge = 0
        self._purge_expired()

    async def _lock_for(self, table: str) -> asyncio.Lock:
        if self._meta_lock is None:
            self._meta_lock = asyncio.Lock()
        async with self._meta_lock:
            lock = self._table_locks.get(table)
            if lock is None:
                lock = asyncio.Lock()
                self._table_locks[table] = lock
            return lock

    def _fresh_row(self, table: str, template_id: str) -> dict[str, Any] | None:
        entry = self._entries.get((table, template_id))
        if entry is None:
            return None
        if time.monotonic() - entry.fetched_at > self._ttl:
            self._entries.pop((table, template_id), None)
            return None
        return entry.value

    async def get_by_ids(
        self,
        slot: str,
        template_ids: list[str],
    ) -> list[dict[str, Any]]:
        self._maybe_purge()
        generation = self._generation
        if slot == REACT_SLOT:
            # e2a 协议包尚未登记 REACT 槽位，仓内字符串接线。
            table = REACT_ENTITY_TABLE
        elif slot == EXECUTION_GUARD_SLOT:
            # e2a 协议包尚未登记 EXECUTION_GUARD 槽位，仓内字符串接线。
            table = EXECUTION_GUARD_ENTITY_TABLE
        elif slot == ADVANCED_CONFIG_SLOT:
            # e2a 协议包尚未登记 ADVANCED_CONFIG 槽位，仓内字符串接线。
            table = ADVANCED_CONFIG_ENTITY_TABLE
        elif slot == SOURCE_CONFIG_SLOT:
            # e2a 协议包尚未登记 SOURCE_CONFIG 槽位，仓内字符串接线。
            table = SOURCE_CONFIG_ENTITY_TABLE
        else:
            try:
                slot_key = TemplateRefSlot(slot)
            except ValueError as exc:
                raise ValueError(
                    f"unknown template_ref slot {slot!r} "
                    f"(known: {[s.value for s in TemplateRefSlot]})"
                ) from exc

            table = SLOT_ENTITY_TABLE[slot_key]
        id_field = (
            "policy_id"
            if slot == TemplateRefSlot.A2A_ACCESS_POLICY.value
            else "template_id"
        )
        refs: list[str] = []
        for raw in template_ids:
            tid = str(raw or "").strip()
            if tid and tid not in refs:
                refs.append(tid)
        if not refs:
            return []

        result: dict[str, dict[str, Any]] = {}
        missing: list[str] = []
        for tid in refs:
            row = self._fresh_row(table, tid)
            if row is not None:
                result[tid] = row
            else:
                missing.append(tid)

        if missing:
            lock = await self._lock_for(table)
            async with lock:
                still_missing: list[str] = []
                for tid in missing:
                    row = self._fresh_row(table, tid)
                    if row is not None:
                        result[tid] = row
                    else:
                        still_missing.append(tid)
                if still_missing:
                    fetched = await db_queries.fetch_templates_by_slot(
                        slot, still_missing
                    )
                    now = time.monotonic()
                    allow_cache_write = generation == self._generation
                    for row in fetched:
                        tid = str(row.get(id_field) or "").strip()
                        if not tid:
                            continue
                        if allow_cache_write:
                            self._entries[(table, tid)] = _CacheEntry(
                                value=row, fetched_at=now
                            )
                        result[tid] = row

        return [result[tid] for tid in refs if tid in result]

    def _cached_optional_row(self, table: str, row_id: str) -> tuple[bool, Any]:
        """命中返回 (True, 行或 None)；过期或不存在返回 (False, None)。"""
        key = (table, row_id)
        entry = self._entries.get(key)
        if entry is None:
            return False, None
        if time.monotonic() - entry.fetched_at > self._ttl:
            self._entries.pop(key, None)
            return False, None
        if entry.value is _ROW_ABSENT:
            return True, None
        if isinstance(entry.value, dict):
            return True, dict(entry.value)
        return True, entry.value

    async def get_optional_row(self, table: str, row_id: str, fetcher) -> Any:
        """按 (表, 行 id) 缓存一行。没有行也记住，刷新时随模板缓存一起清掉。

        和 MCP / 模型 / 技能同一本缓存、同一小时过期时间。调用方拿到的是拷贝，
        改返回值不会改掉缓存里的那一行。查询抛错不写入，下一轮可以再查。
        """
        self._maybe_purge()
        hit, value = self._cached_optional_row(table, row_id)
        if hit:
            return value
        generation = self._generation
        lock = await self._lock_for(table)
        async with lock:
            hit, value = self._cached_optional_row(table, row_id)
            if hit:
                return value
            loaded = await fetcher()
            if generation == self._generation:
                stored: Any = _ROW_ABSENT if loaded is None else loaded
                if isinstance(stored, dict):
                    stored = dict(stored)
                self._entries[(table, row_id)] = _CacheEntry(
                    value=stored, fetched_at=time.monotonic()
                )
            if isinstance(loaded, dict):
                return dict(loaded)
            return loaded


_template_entity_cache = TemplateEntityCache()
_resource_row_cache = _TtlSingleFlightCache(ttl_seconds=600.0)
_agent_template_cache = _TtlSingleFlightCache(ttl_seconds=600.0)


def invalidate_template_entity_cache() -> None:
    _template_entity_cache.invalidate()


def invalidate_enterprise_config_caches() -> None:
    """失效企业配置相关进程缓存（模板实体 + 实例/模板行）。"""
    _template_entity_cache.invalidate()
    _resource_row_cache.invalidate()
    _agent_template_cache.invalidate()
    logger.info("[AgentPerf] enterprise config caches invalidated")


async def _fetch_slot_entities(
    slot: str,
    template_ids: list[str],
) -> list[dict[str, Any]]:
    # 进程级 TTL/单飞缓存只给企业版；个人版每次直查，保持原路径。
    if is_enterprise():
        entities = await _template_entity_cache.get_by_ids(slot, template_ids)
    else:
        entities = await db_queries.fetch_templates_by_slot(slot, template_ids)
    requested = {str(tid or "").strip() for tid in template_ids} - {""}
    id_field = (
        "policy_id"
        if slot == TemplateRefSlot.A2A_ACCESS_POLICY
        else "template_id"
    )
    found = {str(row.get(id_field) or "").strip() for row in entities} - {""}
    missing = requested - found
    if missing:
        logger.warning(
            "[enterprise_config] templates not found: slot=%r template_ids=%s",
            slot,
            sorted(missing),
        )
    return entities


async def _fetch_instance_agent_resource(resource_id: str) -> dict[str, Any] | None:
    rid = str(resource_id or "").strip()
    if not rid:
        return None

    async def _load() -> dict[str, Any] | None:
        rows = await db_queries.list_records(
            "instance_agent_resource",
            filters={"enabled": True, "resource_id": rid},
        )
        return rows[0] if rows else None

    if not is_enterprise():
        return await _load()
    return await _resource_row_cache.get_or_fetch(f"iar:{rid}", _load)


async def _fetch_agent_template_row(template_id: str, *, refresh: bool = False) -> dict[str, Any] | None:
    tid = str(template_id or "").strip()
    if not tid:
        return None

    async def _load() -> dict[str, Any] | None:
        rows = await db_queries.list_records(
            "agent_template",
            filters={"enabled": True, "template_id": tid},
        )
        return rows[0] if rows else None

    # Agent ID credentials may change while an off/routing process stays alive.
    # A new request must not retain a removed secret for the template cache TTL.
    if refresh or not is_enterprise():
        return await _load()
    return await _agent_template_cache.get_or_fetch(f"at:{tid}", _load)


def _literal_slot_template_id_map(
    refs: dict[str, list[str]],
) -> dict[str, list[str]]:
    """A2A 策略仅接受一个字面 policy_id，其余槽位保持原引用。"""
    slot_template_id_map = dict(refs)
    policy_refs = slot_template_id_map.get(TemplateRefSlot.A2A_ACCESS_POLICY)
    if policy_refs is None:
        return slot_template_id_map
    if (
        len(policy_refs) != 1
        or policy_refs[0].startswith("${")
        or " or " in policy_refs[0].lower()
    ):
        slot_template_id_map.pop(TemplateRefSlot.A2A_ACCESS_POLICY, None)
    return slot_template_id_map


async def load_effective_enterprise_config(
    request: AgentRequest | Any,
    slots: Collection[TemplateRefSlot],
) -> EffectiveEnterpriseConfig | None:
    """按 ``request.bot_id``（即 ``instance_agent_resource.resource_id``）加载 Agent 实例生效配置。

    读取实例 Agent 资源 → ``agent_template`` → 按 ``template_ref`` 中的
    ``template_id`` 加载模型等模板实体。
    """
    if not is_enterprise():
        return None

    ctx = routing_context_from_request(request)
    if not slots:
        raise ValueError("slots must not be empty")

    rid = str(ctx.bot_id or "").strip()
    if not rid:
        logger.warning(
            "[enterprise_config] bot_id(resource_id) missing in request context %s",
            ctx.as_dict(),
        )
        return None

    # slots 允许 TemplateRefSlot 枚举或裸字符串混入（react 槽位在 e2a 协议包
    # 登记前以字符串接线），统一取 .value 收敛成字符串集合。
    load_slots = frozenset(
        slot.value if isinstance(slot, TemplateRefSlot) else str(slot)
        for slot in slots
    )

    resource_row = await _fetch_instance_agent_resource(rid)
    if resource_row is None:
        logger.warning(
            "[enterprise_config] instance_agent_resource not found or disabled: "
            "resource_id=%r",
            rid,
        )
        return None

    ref_template_id = str(resource_row.get("ref_template_id") or "").strip()
    if not ref_template_id:
        logger.warning(
            "[enterprise_config] instance_agent_resource missing ref_template_id: resource_id=%r",
            rid,
        )
        return None

    identity = read_agent_identity(getattr(request, "metadata", None))
    agent_template_row = await _fetch_agent_template_row(
        ref_template_id, refresh=bool(identity.get("agent_id")),
    )
    if agent_template_row is None:
        logger.warning(
            "[enterprise_config] agent_template not found or disabled: "
            "resource_id=%r ref_template_id=%r",
            rid,
            ref_template_id,
        )
        return None

    agent_client_credentials = select_agent_credentials(agent_template_row, identity)
    data = agent_template_row.get("data")
    if isinstance(data, dict) and MANAGED_CLIENTS in data:
        public_data = data.copy()
        del public_data[MANAGED_CLIENTS]
        agent_template_row = {**agent_template_row, "data": public_data}
    merged_refs = normalize_template_ref(agent_template_row.get("template_ref"))
    filtered_refs = {
        slot: refs
        for slot, refs in merged_refs.items()
        if slot in load_slots
    }

    if not filtered_refs:
        logger.warning(
            "[enterprise_config] agent_template has no template_ref for resource_id=%r slots=%s",
            rid,
            sorted(load_slots),
        )
        return None

    slot_template_id_map = _literal_slot_template_id_map(filtered_refs)
    if not slot_template_id_map:
        logger.warning(
            "[enterprise_config] agent template_ref has no valid references "
            "for resource_id=%r refs=%s",
            rid,
            filtered_refs,
        )
        return None

    result = EffectiveEnterpriseConfig(
        routing=ctx,
        resource_id=rid,
        instance_agent_resource=resource_row,
        ref_template_id=ref_template_id,
        agent_template=agent_template_row,
        agent_client_credentials=agent_client_credentials,
        template_ref=slot_template_id_map,
        debug={
            "load_slots": sorted(load_slots),
        },
    )

    for slot, template_ids in slot_template_id_map.items():
        try:
            entities = await _fetch_slot_entities(slot, template_ids)
        except Exception as exc:
            # A2A 策略、react 与执行护栏失败降级（warning 后跳过该槽位，不拖垮其余槽位）：
            # 对应表随 gateway 建表发版，当前环境未建表时查询会抛错，不能让配置了这些
            # 引用的实例整体加载失败。
            if slot not in (
                TemplateRefSlot.A2A_ACCESS_POLICY,
                REACT_SLOT,
                EXECUTION_GUARD_SLOT,
                ADVANCED_CONFIG_SLOT,
                SOURCE_CONFIG_SLOT,
            ):
                raise
            logger.warning(
                "[enterprise_config] %s slot load failed: resource_id=%r "
                "template_ids=%s error_type=%s",
                slot,
                rid,
                template_ids,
                type(exc).__name__,
            )
            continue
        if entities:
            _apply_slot_entities(result, slot, entities)

    # Swarmflow 企业策略：来自集群级 team_swarmflow_policy（管理面配额管理页
    # 推送，gateway 共享库/本地镜像），按 match_expr 命中 + priority 取最高。
    # 原 expert_package_template.swarmflow 引用链来源已废弃。
    try:
        from jiuwenswarm.enterprise.team.swarmflow_policy import (
            resolve_enterprise_swarmflow,
        )

        result.swarmflow = await resolve_enterprise_swarmflow(request)
    except Exception:
        logger.warning(
            "[enterprise_config] swarmflow load failed: resource_id=%r",
            rid,
            exc_info=True,
        )
        result.swarmflow = None
        # 加载失败 ≠ 策略缺省：置位标记，解析侧按 fail-closed 关门，避免
        # 瞬时故障把管理员可能已禁止的 Swarmflow 门禁静默放开。
        result.swarmflow_load_failed = True

    result.a2ui_config = await _fetch_a2ui_config_safe(
        ref_template_id,
        resource_id=rid,
    )

    if not _any_requested_slot_loaded(result, load_slots):
        logger.warning(
            "[enterprise_config] no template entities loaded for resource_id=%r "
            "template_ref=%s ctx=%s slots=%s",
            rid,
            slot_template_id_map,
            ctx.as_dict(),
            sorted(load_slots),
        )
        return None

    a4p_enabled_log = None
    if result.advanced_config:
        first = result.advanced_config[0]
        if isinstance(first, dict):
            a4p_enabled_log = first.get("a4p_enabled")
    logger.info(
        "[enterprise_config] loaded enterprise config by resource_id=%r slots=%s "
        "a4p_enabled=%s a2ui_enabled=%s",
        rid,
        sorted(load_slots),
        a4p_enabled_log,
        (
            result.a2ui_config.get("enabled")
            if isinstance(result.a2ui_config, dict)
            else None
        ),
    )
    return result


async def _fetch_a2ui_config_safe(
    agent_template_id: str,
    *,
    resource_id: str,
) -> dict[str, Any] | None:
    """读取 a2ui_config；查询失败返回 None（后续 apply fail closed）。

    企业版走模板实体缓存（与 MCP / 模型 / 技能相同的一小时 TTL，管理面
    refresh 时 ``invalidate_template_entity_cache`` 一并清掉）。个人版直查，
    不写入这本进程缓存。
    """
    tid = str(agent_template_id or "").strip()
    if not tid:
        return None

    async def _load() -> dict[str, Any] | None:
        return await db_queries.fetch_a2ui_config(tid)

    try:
        # 进程级 TTL/单飞缓存只给企业版；个人版每次直查，保持原路径。
        if is_enterprise():
            return await _template_entity_cache.get_optional_row(
                "a2ui_config", tid, _load
            )
        return await _load()
    except Exception:
        logger.warning(
            "[enterprise_config] a2ui_config load failed: resource_id=%r "
            "agent_template_id=%r",
            resource_id,
            agent_template_id,
            exc_info=True,
        )
        return None


__all__ = (
    "DEFAULT_AGENT_LOAD_SLOTS",
    "EffectiveEnterpriseConfig",
    "TemplateRefSlot",
    "invalidate_enterprise_config_caches",
    "invalidate_template_entity_cache",
    "load_effective_enterprise_config",
    "routing_context_from_request",
)
