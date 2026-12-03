# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Builder for ExternalMemoryRail — single entry point, config-driven.

Dispatches on `memory.external.provider`:
  - openjiuwen  -> OpenJiuwenMemoryProvider (builds its own KV/Vector/DB from config)
  - mem0        -> Mem0MemoryProvider
  - openviking  -> OpenVikingMemoryProvider
  - <plugin>    -> user-installed plugin from ~/.jiuwenswarm/plugins/memory/
  - ""          -> disabled (returns None)

``build_memory_provider`` is the provider-selection single source of truth;
``build_external_memory_rail`` (single agent) and the swarm team rail provider
(``swarm.team_external_memory``) both consume it.

Any failure returns None — the main flow is never blocked.
"""

import asyncio
import logging
import os
import time
from typing import Any, Dict, Optional

from jiuwenswarm.perf.config import get_perf_summary_config
from jiuwenswarm.perf.context import get_request_context
from jiuwenswarm.perf.timing_log import emit_timing

from .external_memory_config import (
    is_cloud_deployment,
    build_openjiuwen_provider_config,
    get_external_memory_config,
)

logger = logging.getLogger(__name__)

_BUILTIN_PROVIDERS = {"openjiuwen", "mem0", "openviking", "officeace_cloud"}


def build_memory_provider(
    config: Optional[Dict[str, Any]] = None,
    session_id: Optional[str] = None,
) -> Optional[Any]:
    """Build the configured ``MemoryProvider``, or None if disabled/failed.

    Single source of truth for external provider selection (builtin names +
    the ``~/.jiuwenswarm/plugins/memory/`` plugin channel). Both mount paths —
    the single-agent ``build_external_memory_rail`` and the swarm team rail
    provider (``swarm.team_external_memory``) — consume this so provider
    selection never drifts between the single-agent and team mounts.

    Args:
        config: Full config dict (``memory.external.*`` selects the provider).
        session_id: Only consumed by the ``officeace_cloud`` timing wrapper
            (perf request context); every provider ignores it otherwise.
    """
    ext_cfg = get_external_memory_config(config)
    provider_name = ext_cfg.get("provider", "")
    if not provider_name:
        return None

    try:
        if provider_name == "openjiuwen":
            return _build_openjiuwen_provider(ext_cfg, config)
        if provider_name == "mem0":
            return _build_mem0_provider(ext_cfg)
        if provider_name == "openviking":
            return _build_openviking_provider(ext_cfg)
        if provider_name == "lakebase":
            return _build_lakebase_provider(ext_cfg)
        if provider_name == "officeace_cloud":
            return _build_officeace_cloud_provider(ext_cfg, session_id=session_id)
        return _load_plugin_provider(
            provider_name, ext_cfg.get("allowed_plugins") or None
        )
    except Exception as exc:
        logger.warning(
            "[ExternalMemoryBuilder] build provider '%s' failed: %s",
            provider_name, exc,
        )
        return None


def build_external_memory_rail(
    config: Optional[Dict[str, Any]] = None,
    workspace_dir: str = ".",
    session_id: Optional[str] = None,
    thread_id: Optional[str] = None,
) -> Optional[Any]:
    """Build an ExternalMemoryRail from config, or None if disabled/failed.

    Provider selection is delegated to :func:`build_memory_provider` (single
    source of truth shared with the swarm team rail provider).

    Args:
        config: Full config dict (memory.external.* selects the provider).
        workspace_dir: Agent workspace directory.
        session_id: relay-claw runtime session id (thread_id 的 sha256 哈希)。
            officeace_cloud 用它做云端 memory session；其他 provider 忽略。
        thread_id: 业务对话 ID（前端 thread_<ts+random>）。PC 端 OfficeAce 记忆
            sync_turn 上报 pc-threads/{thread_id}/messages 用它。云端 provider 不消费。
    """
    try:
        from openjiuwen.harness.rails import ExternalMemoryRail
    except Exception as exc:
        logger.warning("[ExternalMemoryBuilder] ExternalMemoryRail import failed: %s", exc)
        return None

    ext_cfg = get_external_memory_config(config)
    provider_name = ext_cfg.get("provider", "")
    if not provider_name:
        return None

    provider = build_memory_provider(config, session_id=session_id)
    if provider is None:
        return None

    # Only officeace_cloud consumes the per-session session_id (for its cloud
    # memory session). Other providers (openjiuwen/mem0/openviking/lakebase)
    # must keep their original "__default__" session_id — passing a real
    # session id would change how they tag/scope stored messages, breaking
    # the "do not affect other providers" requirement.
    if provider_name == "officeace_cloud" and session_id:
        rail_session_id = session_id
    else:
        rail_session_id = "__default__"

    # thread_id 仅 officeace_cloud PC 端消费（sync_turn 上报）。
    rail_thread_id = thread_id if provider_name == "officeace_cloud" else None

    try:
        rail = ExternalMemoryRail(
            provider,
            user_id=ext_cfg.get("user_id", "__default__"),
            scope_id=ext_cfg.get("scope_id", "__default__"),
            session_id=rail_session_id,
            thread_id=rail_thread_id,
        )
        logger.info(
            "[ExternalMemoryBuilder] ExternalMemoryRail built (provider=%s, session_id=%s, thread_id=%s)",
            provider_name,
            (rail_session_id or "default"),
            (rail_thread_id or "(none)"),
        )
        return rail
    except Exception as exc:
        logger.warning("[ExternalMemoryBuilder] rail construction failed: %s", exc)
        return None


def _build_openjiuwen_provider(ext_cfg: Dict[str, Any], full_config: Optional[Dict[str, Any]] = None):
    from openjiuwen.core.memory.external.openjiuwen_memory_provider import (
        OpenJiuwenMemoryProvider,
    )
    provider_config, scope_config = build_openjiuwen_provider_config(ext_cfg, full_config)
    return OpenJiuwenMemoryProvider(config=provider_config, scope_config=scope_config)


def _build_mem0_provider(ext_cfg: Dict[str, Any]):
    from openjiuwen.core.memory.external.mem0_provider import Mem0MemoryProvider

    mem0_cfg = ext_cfg.get("mem0") or {}
    api_key = mem0_cfg.get("api_key") or os.environ.get("MEM0_API_KEY", "")
    user_id = mem0_cfg.get("user_id") or os.environ.get("MEM0_USER_ID", "jiuwenswarm-user")
    agent_id = mem0_cfg.get("agent_id") or os.environ.get("MEM0_AGENT_ID", "jiuwenswarm")
    rerank = bool(mem0_cfg.get("rerank", True))

    provider = Mem0MemoryProvider(
        api_key=api_key,
        user_id=user_id,
        agent_id=agent_id,
        rerank=rerank,
    )
    if not provider.is_available():
        logger.warning("[ExternalMemoryBuilder] Mem0 unavailable (no API key)")
        return None
    return provider


def _build_openviking_provider(ext_cfg: Dict[str, Any]):
    from openjiuwen.core.memory.external.openviking_memory_provider import (
        OpenVikingMemoryProvider,
    )

    vk_cfg = ext_cfg.get("openviking") or {}
    endpoint = vk_cfg.get("endpoint") or os.environ.get("OPENVIKING_ENDPOINT", "")
    api_key = vk_cfg.get("api_key") or os.environ.get("OPENVIKING_API_KEY", "")
    account = vk_cfg.get("account") or os.environ.get("OPENVIKING_ACCOUNT", "root")
    user = vk_cfg.get("user") or os.environ.get("OPENVIKING_USER", "default")

    provider = OpenVikingMemoryProvider(
        endpoint=endpoint,
        api_key=api_key,
        account=account,
        user=user,
    )
    if not provider.is_available():
        logger.warning("[ExternalMemoryBuilder] OpenViking unavailable (no endpoint)")
        return None
    return provider


def _build_lakebase_provider(ext_cfg: Dict[str, Any]):
    """Build LakeBase (DBay) external memory provider.

    LakeBase provides:
    - Semantic memory storage and retrieval via pgvector
    - Multiple memory types (fact, episode, procedural, etc.)
    - Trait extraction via digest API
    - Multi-workspace support via base switching

    Config shape (memory.external.lakebase):
        api_key: str       # LakeBase API key (required)
        base_url: str      # LakeBase API endpoint (default: localhost:8080)
        base_id: str       # Memory base ID (workspace)
        database_id: str   # Database ID for branching
        timeout: float     # HTTP request timeout
    """
    from openjiuwen.core.memory.external.lakebase_memory_provider import (
        LakeBaseMemoryProvider,
    )

    lb_cfg = ext_cfg.get("lakebase") or {}
    api_key = lb_cfg.get("api_key") or os.environ.get("LAKEBASE_API_KEY", "")
    base_url = lb_cfg.get("base_url") or os.environ.get(
        "LAKEBASE_API_URL", "http://localhost:8080/api/v1"
    )
    base_id = lb_cfg.get("base_id") or os.environ.get("LAKEBASE_MEM_BASE_ID", "mem_default")
    database_id = lb_cfg.get("database_id") or os.environ.get(
        "LAKEBASE_DATABASE_ID", "db_agent_memory"
    )
    timeout = float(lb_cfg.get("timeout") or 60.0)

    if not api_key:
        logger.warning("[ExternalMemoryBuilder] LakeBase unavailable (no api_key)")
        return None

    provider = LakeBaseMemoryProvider(
        api_key=api_key,
        base_url=base_url,
        base_id=base_id,
        database_id=database_id,
        timeout=timeout,
    )

    if not provider.is_available():
        logger.warning("[ExternalMemoryBuilder] LakeBase unavailable (config incomplete)")
        return None

    logger.info(
        "[ExternalMemoryBuilder] LakeBase provider built: base_url=%s, base_id=%s",
        base_url, base_id,
    )
    return provider


def _build_officeace_cloud_provider(
    ext_cfg: Dict[str, Any],
    *,
    session_id: str | None = None,
):
    """Build OfficeAce memory provider (cloud or PC form).

    OfficeAce memory is a long-term memory service shared by cloud and PC
    deployments. 凭据/endpoint 直接读 config/env（无 pre-session 级别）——
    relay-claw 不再经 chat.send params 下发 per-session 凭据，provider 构造时
    一次性绑定静态配置。

    Deployment dispatch:
        cloud → :class:`OfficeAceMemoryCloudProvider` (AgentArts SDK search,
            sync_turn no-op; relay-claw reports conversations directly).
        pc    → :class:`OfficeAceMemoryPcProvider` (chat-service appapi search
            + pc-threads messages sync_turn).

    Args:
        ext_cfg: ``memory.external`` config slice (contains the
            ``officeace_cloud`` sub-section).

    Config shape (memory.external.officeace_cloud):
        base_url: str    # OfficeAce memory endpoint
        api_key: str     # 凭据（config 或 AGENTARTS_MEMORY_API_KEY 环境变量）
        space_id: str    # space/library id（云端消费，PC 端不用）
    """
    oa_cfg = ext_cfg.get("officeace_cloud") or {}
    base_url = oa_cfg.get("base_url") or os.environ.get("AGENTARTS_MEMORY_BASE_URL", "")
    api_key = oa_cfg.get("api_key") or os.environ.get("AGENTARTS_MEMORY_API_KEY", "")
    space_id = oa_cfg.get("space_id") or os.environ.get("AGENTARTS_MEMORY_SPACE_ID", "")
    actor_id = ext_cfg.get("user_id") or ""

    if is_cloud_deployment():
        from openjiuwen.core.memory.external.office_ace_memory_cloud_provider import (
            OfficeAceMemoryCloudProvider,
        )

        provider = OfficeAceMemoryCloudProvider(
            base_url=base_url or None,
            api_key=api_key,
            space_id=space_id,
            actor_id=actor_id,
        )
        logger.info(
            "[ExternalMemoryBuilder] OfficeAce cloud provider built: "
            "base_url=%s, api_key=%s, space_id=%s",
            base_url, bool(api_key), bool(space_id),
        )
        return provider

    from openjiuwen.core.memory.external.office_ace_memory_pc_provider import (
        OfficeAceMemoryPcProvider,
    )

    provider_class = OfficeAceMemoryPcProvider
    if get_perf_summary_config().timing_logs_enabled:
        class TimedPcProvider(OfficeAceMemoryPcProvider):
            async def prefetch(self, query: str, **kwargs: Any) -> str:
                if not query:
                    return await super().prefetch(query, **kwargs)
                ctx = get_request_context(session_id=session_id) or {}
                started_at = time.monotonic()
                status = "error"
                try:
                    result = await super().prefetch(query, **kwargs)
                    status = "ok" if result else "empty_or_fallback"
                    return result
                except asyncio.CancelledError:
                    # The SDK's wait_for also cancels prefetch on timeout.
                    status = "cancelled"
                    raise
                except TimeoutError:
                    status = "timeout"
                    raise
                finally:
                    emit_timing(
                        "agent.memory.recall", (time.monotonic() - started_at) * 1000,
                        status=status, source="prefetch", provider="officeace_cloud",
                        rid=ctx.get("request_id"), sid=ctx.get("session_id") or session_id,
                        trace_id=ctx.get("trace_id"),
                    )

        provider_class = TimedPcProvider

    provider = provider_class(
        base_url=base_url or None,
        api_key=api_key,
        actor_id=actor_id,
    )
    logger.info(
        "[ExternalMemoryBuilder] OfficeAce pc provider built: "
        "base_url=%s, api_key=%s, actor_id=%s",
        base_url, bool(api_key), actor_id or "(none)",
    )
    return provider


def _load_plugin_provider(name: str, allowed: Optional[list] = None):
    try:
        from .plugin_discovery import load_memory_plugin
    except ImportError:
        logger.warning(
            "[ExternalMemoryBuilder] plugin '%s' requested but plugin_discovery not yet available",
            name,
        )
        return None
    return load_memory_plugin(name, allowed_plugins=allowed)
