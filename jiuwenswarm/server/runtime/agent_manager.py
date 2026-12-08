# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentManager - 管理 Agent 实例."""

from __future__ import annotations

import asyncio
import contextvars
import json
import inspect
import logging
import os
import time
import uuid
from typing import Any, TYPE_CHECKING
from weakref import WeakValueDictionary

from jiuwenswarm.common.e2a.acp.protocol import build_acp_initialize_result

from jiuwenswarm.agents.harness.team import get_team_manager
from jiuwenswarm.agents.harness.team.team_manager import peek_team_manager
from jiuwenswarm.common.config import get_config, get_default_models
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.common.local_env_config import (
    apply_env_overrides_to_active,
    apply_env_removals,
    bind_agent_env_ns,
    bind_task_env_overlay,
    build_effective_env_overlay,
    promote_staged_env,
    replace_active_env,
    reset_agent_env_ns,
    reset_task_env_overlay,
    seal_env_mapping,
    stage_env_overrides,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    infer_multimodal_env_removals,
    merge_reload_env_snapshot,
    sync_multimodal_env_omission_state,
)
from jiuwenswarm.server.runtime.reload_result import (
    ReloadAggregateResult,
    ReloadResult,
    log_agent_config_hot_reload,
    log_agent_config_hot_reload_replay,
    log_reload_config_changes,
)
from jiuwenswarm.agents.harness.common.rails.skill_credential_injection_rail import (
    coalesce_config_skill_envs,
)

from jiuwenswarm.server.runtime.session_owner_routing import bind_request_to_session_owner

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm


logger = logging.getLogger(__name__)


ACP_DEFAULT_CAPABILITIES: dict[str, Any] = build_acp_initialize_result()

# Disk control-plane RPCs: list/rollback archives via EvolutionStore only.
# Must not call create_instance() (which constructs llm clients).
_DISK_ONLY_EVOLUTION_METHODS: frozenset[str] = frozenset(
    {
        "skills.evolution.archives",
        "skills.evolution.rollback",
    }
)


def _normalize_channel_id(channel_id: str | None) -> str:
    return str(channel_id or "default").strip() or "default"


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "")
    try:
        return int(raw) if raw.strip() else default
    except ValueError:
        return default


def _session_id_prefix_for_channel(channel_id: str | None) -> str:
    """Path-safe session id prefix; may differ from logical ``channel_id``.

    Cron scheduler uses channel ``__cron__`` for routing, but ids like
    ``__cron___{ts}_{uuid}`` fail the session-id whitelist and cannot be
    used as sessions directory names.
    """
    channel_key = _normalize_channel_id(channel_id)
    if channel_key == "__cron__":
        return "cron"
    return channel_key


def _normalize_mode(mode: str | None) -> str:
    return str(mode or "agent").strip() or "agent"


def _normalize_sub_mode(sub_mode: str | None) -> str:
    return str(sub_mode or "").strip()


def _normalize_project_dir(project_dir: str | None) -> str:
    raw = str(project_dir or "").strip()
    if not raw:
        return ""
    try:
        return os.path.normcase(os.path.abspath(os.path.expanduser(raw)))
    except Exception:
        return raw


# 单 agent 的 plan 是**会话运行期状态**（``DeepAgentState.plan_mode``），不是另一种
# agent 装配：plan 与非 plan 用的是同一套 rails 和工具，差别只在模型这一轮能看到
# 哪些工具。所以这里把 plan 子模式并回它的普通形态，用户开关 Plan 时命中同一个
# 实例——否则换实例就等于换掉 ``context_engine``，整段对话历史会凭空消失。
#
# 集群不在此列：``team.plan`` 解析出的子模式是 ``team``，本来就不带 plan。
_PLAN_SUB_MODE_ALIASES: dict[str, str] = {
    "agent": "",
    "code": "normal",
}


def collapse_plan_sub_mode(mode: str | None, sub_mode: str | None) -> str:
    """把单 agent 的 ``plan`` 子模式并回普通子模式。

    Args:
        mode: 归一化前后的 manager mode。
        sub_mode: 归一化前后的子模式。

    Returns:
        并轨后的子模式；非单 agent plan 时原样返回。
    """
    sub_mode_key = _normalize_sub_mode(sub_mode)
    if sub_mode_key != "plan":
        return sub_mode_key
    return _PLAN_SUB_MODE_ALIASES.get(_normalize_mode(mode), sub_mode_key)


def _make_agent_cache_key(mode: str | None, sub_mode: str | None, project_dir: str | None) -> str:
    mode_key = _normalize_mode(mode)
    sub_mode_key = collapse_plan_sub_mode(mode_key, sub_mode)
    project_key = _normalize_project_dir(project_dir)
    return f"{mode_key}:{sub_mode_key}:{project_key}"


_SESSION_AGENT_MAX_LIVE_ENV = "JIUWENSWARM_SESSION_AGENT_MAX_LIVE"


def _session_agent_max_live_default() -> int:
    """Cap on live projectless per-session top-level agents (default 50); ``0`` disables.

    Only keys whose cache key embeds ``:session:`` are counted, so shared
    project agents (a project_dir is set) are never evicted by this cap.
    Override via ``JIUWENSWARM_SESSION_AGENT_MAX_LIVE`` at process start.
    Non-numeric or negative values warn and fall back to the default so a bad
    deploy cannot disable the cap accidentally.
    """
    default = 50
    raw = os.environ.get(_SESSION_AGENT_MAX_LIVE_ENV)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        logger.warning(
            "[AgentManager] ignoring non-numeric %s=%s",
            _SESSION_AGENT_MAX_LIVE_ENV,
            raw,
        )
        return default
    if value < 0:
        logger.warning(
            "[AgentManager] ignoring negative %s=%s",
            _SESSION_AGENT_MAX_LIVE_ENV,
            raw,
        )
        return default
    return value


def _build_acp_agent_config(extra_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the dedicated ACP agent profile config.

    ACP sessions should use ACP-native filesystem/terminal tools instead of the
    default openjiuwen filesystem/bash toolchain.
    """
    config: dict[str, Any] = {
        "agent_name": "acp_agent",
        "channel_id": "acp",
        "tool_profile": "acp",
        "enable_filesystem_rail": True,
    }
    if isinstance(extra_config, dict):
        config.update(extra_config)
    config["channel_id"] = "acp"
    config["tool_profile"] = "acp"
    return config


_INTERRUPT_RESUME_SOURCES = frozenset(
    {"permission_interrupt", "confirm_interrupt", "ask_user_interrupt"}
)


def _is_cron_session_request(request: Any) -> bool:
    """Whether this request targets a cron_* execution session."""
    return str(getattr(request, "session_id", "") or "").strip().startswith("cron_")


def _is_interrupt_resume_request(request: Any) -> bool:
    """HITL / permission resume (any channel), not a plain follow-up chat.send."""
    params = getattr(request, "params", None)
    if not isinstance(params, dict):
        return False
    source = str(params.get("source") or "").strip()
    if source not in _INTERRUPT_RESUME_SOURCES:
        return False
    # Align with ``_prepare_code_mode_chat_turn`` interrupt continuation.
    if not isinstance(params.get("answers"), list):
        return False
    return bool(str(params.get("request_id") or "").strip())


def _is_cron_permission_resume(request: Any) -> bool:
    """cron_* + permission_interrupt (legacy helper; prefer interrupt-resume)."""
    params = getattr(request, "params", None)
    return (
        _is_cron_session_request(request)
        and isinstance(params, dict)
        and str(params.get("source") or "") == "permission_interrupt"
    )


def _cron_permission_resume_channel(request: Any) -> str:
    """Fallback lookup channel when interrupt resume has no live session owner.

    cron_* job pauses live on ``__cron__``; plain web follow-up stays on
    ``request.channel_id``. Outbound replies always use ``request.channel_id``.
    """
    if _is_cron_session_request(request) and _is_interrupt_resume_request(request):
        return "__cron__"
    return str(getattr(request, "channel_id", "") or "")


# 旧名：曾把所有 cron_* 续聊都绑到 __cron__；现仅审批 fallback 用。
_cron_agent_channel_for_request = _cron_permission_resume_channel


class AgentManager:
    """管理多个 Agent 实例.

    支持多种通道:
    - "acp": ACP 协议通道
    - "default": 默认通道
    """

    # 类级兜底：测试可用 object.__new__ 绕过 __init__ 构造实例（见
    # test_facade_mode_compatibility 的 fixture），此类实例视为未启用驱逐。
    # 真实实例由 __init__ 用环境变量解析结果覆盖。
    _session_agent_max_live = 0

    def __init__(
        self,
        *,
        agent_id: str | None = None,
        service_id: str | None = None,
        user_workspace_dir: Any | None = None,
        config_base: Any | None = None,
        env_overrides: dict[str, Any] | None = None,
        last_reload_trace_id: str | None = None,
        env_agent_id: str | None = None,
        env_service_id: str | None = None,
        workspace_key: str | None = None,
    ) -> None:
        self.agents: dict[str, dict[str, "JiuWenSwarm"]] = {}
        # Snapshot of the optional PersonalContext runtime switch.  New
        # cached agents inherit it before their first rail synchronization.
        self._personal_context_runtime_enabled: bool = False
        # 记录每个 (channel_id, mode) 的创建参数, 便于 recreate_agent 立刻重建
        self._agent_create_params: dict[str, dict[str, dict[str, Any]]] = {}
        self._client_capabilities_by_channel: dict[str, dict[str, Any]] = {}
        self._latest_env_overrides: dict[str, Any] = dict(env_overrides) if env_overrides else {}
        self._latest_env_snapshot: dict[str, Any] | None = None
        if isinstance(config_base, dict):
            self._latest_config_base: dict[str, Any] | None = dict(config_base)
        else:
            self._latest_config_base = config_base
        self._last_reload_trace_id: str | None = last_reload_trace_id
        # 租户环境命名空间标识（用于 env tip 袋的 (service_id, agent_id) 键）
        self.agent_id = agent_id or "default"
        self.service_id = service_id or "default"
        self._env_agent_id: str = env_agent_id or agent_id or "default"
        self._env_service_id: str = env_service_id or service_id or "default"
        self._workspace_key: str = (workspace_key or "").strip() or "default"
        self._user_workspace_dir = user_workspace_dir
        self._skill_manager = None
        self._skill_manager_lock = asyncio.Lock()
        if env_overrides is not None and isinstance(env_overrides, dict):
            omission_removals = infer_multimodal_env_removals(
                None,
                env_overrides,
                active_env=None,
                service_id=self._env_service_id,
                agent_id=self._env_agent_id,
            )
            if omission_removals:
                apply_env_removals(
                    omission_removals,
                    service_id=self._env_service_id,
                    agent_id=self._env_agent_id,
                )
            sync_multimodal_env_omission_state(
                omission_removals,
                env_overrides,
                service_id=self._env_service_id,
                agent_id=self._env_agent_id,
            )
            self._latest_env_overrides = seal_env_mapping(
                merge_reload_env_snapshot(None, env_overrides)
            )
            apply_env_overrides_to_active(
                env_overrides,
                service_id=self._env_service_id,
                agent_id=self._env_agent_id,
            )
        # reload 串行锁: 防止并发 reload 叠加导致内存爆炸
        self._reload_lock: asyncio.Lock = asyncio.Lock()
        self._last_reload_fingerprint: str | None = None
        self._latest_effective_config: dict[str, Any] | None = None
        # A cached root may be returned before its first session processor or
        # child adapter exists. Track the request task that borrowed it so
        # disconnect cleanup cannot tear it down in that gap.
        self._agent_borrowers: dict[int, set[asyncio.Task]] = {}
        self._agent_pins: dict[int, int] = {}
        # LRU bookkeeping for the per-session agent cap (see
        # _evict_lru_session_agents_if_over_cap).  Keyed by id(agent).
        self._agent_last_used: dict[int, float] = {}
        self._session_agent_max_live = _session_agent_max_live_default()
        self._pending_idle_retirements: set[int] = set()
        self._retirement_tasks: dict[int, asyncio.Task] = {}
        # 周期清扫逐项目根缓存(issue#6787):会话 adapter 由 TTL 逐出时没有
        # 管理器参与的退出路径,Web 逐会话项目根会无限累积直至 OOM。默认
        # 60s 扫一次,仅回收"无会话运行时/无在途借用/无后台 pin"的空闲根。
        self._idle_root_sweep_interval = _env_int(
            "JIUWENSWARM_AGENT_IDLE_ROOT_SWEEP_INTERVAL", 60
        )
        self._idle_root_sweep_task: asyncio.Task | None = None
        self._agent_create_locks: WeakValueDictionary[
            tuple[str, str], asyncio.Lock
        ] = WeakValueDictionary()
        # 上一次默认模型的连接身份快照 (diff_key -> ModelClientConfig), 用于
        # 模型热更新后关闭"已被删除/改掉凭证"的 LLM 连接 (增量关闭)。
        self._last_model_conn_configs: dict[tuple, Any] = {}
        # create_token 幂等表容量帽(FIFO):保证 ack 丢失后同 token 重投仍命中
        # 原 claim,同时内存上界 8192 条 ≈ 12MB(issue#5240 残余 + MR#8528 检视)。
        self._session_create_tokens_max = 8192
        self._session_create_tokens: dict[tuple[str, str], tuple[Any, Any]] = {}
        self._session_create_token_lock = asyncio.Lock()
        from jiuwenswarm.server.runtime.agent_warm_pool import AgentWarmPool

        self.warm_pool = AgentWarmPool(self)
        if self._user_workspace_dir is not None and is_enterprise():
            logger.info(
                "[AgentManager] enterprise init: agent_id=%s service_id=%s "
                "workspace_key=%s user_workspace=%s",
                self.agent_id,
                self.service_id,
                self._workspace_key,
                self._user_workspace_dir,
            )

    @property
    def env_agent_id(self) -> str:
        """Return the env namespace agent_id for this manager."""
        return self._env_agent_id

    @property
    def env_service_id(self) -> str:
        """Return the env namespace service_id for this manager."""
        return self._env_service_id

    def _get_agent_create_lock(
        self,
        channel_key: str,
        cache_key: str,
    ) -> asyncio.Lock:
        lock_key = (channel_key, cache_key)
        create_lock = self._agent_create_locks.get(lock_key)
        if create_lock is None:
            create_lock = asyncio.Lock()
            self._agent_create_locks[lock_key] = create_lock
        return create_lock

    async def _get_or_create_skill_manager(self):
        """Return the one SkillManager owned by this tenant workspace."""
        if self._skill_manager is not None:
            return self._skill_manager
        async with self._skill_manager_lock:
            if self._skill_manager is not None:
                return self._skill_manager
            from pathlib import Path

            from jiuwenswarm.common.utils import (
                collapse_nested_agent_workspace_dir,
                get_agent_workspace_dir,
                get_agent_workspace_relative_dir,
            )
            from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
            from jiuwenswarm.server.runtime.skill.workspace_provider import (
                SkillWorkspaceProvider,
                SkillWorkspaceUnavailable,
            )

            if self._user_workspace_dir is not None:
                workspace_dir = collapse_nested_agent_workspace_dir(
                    Path(self._user_workspace_dir) / get_agent_workspace_relative_dir()
                )
            elif is_enterprise():
                raise SkillWorkspaceUnavailable(
                    "enterprise tenant workspace was not resolved"
                )
            else:
                workspace_dir = collapse_nested_agent_workspace_dir(
                    get_agent_workspace_dir()
                )
            self._skill_manager, _created = SkillWorkspaceProvider().get_or_create_manager(
                workspace_dir,
                require_valid_state=is_enterprise(),
                factory=lambda ready: SkillManager(
                    workspace_dir=str(ready.workspace_dir),
                    service_id=self.service_id,
                    agent_id=self.agent_id,
                ),
            )
            return self._skill_manager

    def _borrow_agent(self, agent: "JiuWenSwarm") -> "JiuWenSwarm":
        try:
            task = asyncio.current_task()
        except RuntimeError:
            task = None
        if task is None:
            return agent
        agent_id = id(agent)
        # 未跑 __init__ 的实例（object.__new__ 构造的测试替身）不记账。
        last_used = getattr(self, "_agent_last_used", None)
        if last_used is not None:
            last_used[agent_id] = time.monotonic()
        borrowers = self._agent_borrowers.setdefault(agent_id, set())
        if task in borrowers:
            return agent
        borrowers.add(task)
        task.add_done_callback(
            lambda completed, aid=agent_id: self._release_agent_borrower(
                aid, completed
            )
        )
        return agent

    def _release_agent_borrower(
        self,
        agent_id: int,
        task: asyncio.Task,
    ) -> None:
        borrowers = self._agent_borrowers.get(agent_id)
        if borrowers is None:
            return
        borrowers.discard(task)
        if borrowers:
            return
        self._agent_borrowers.pop(agent_id, None)
        self._schedule_pending_idle_retirement(agent_id)

    def pin_agent(self, agent: "JiuWenSwarm") -> None:
        """Keep a cached agent alive for a persistent background owner."""
        agent_id = id(agent)
        self._agent_pins[agent_id] = self._agent_pins.get(agent_id, 0) + 1

    def unpin_agent(self, agent: "JiuWenSwarm") -> None:
        """Release one persistent background ownership reference."""
        agent_id = id(agent)
        remaining = self._agent_pins.get(agent_id, 0) - 1
        if remaining > 0:
            self._agent_pins[agent_id] = remaining
            return
        self._agent_pins.pop(agent_id, None)
        self._schedule_pending_idle_retirement(agent_id)

    def _has_agent_borrowers(
        self,
        agent: "JiuWenSwarm",
        *,
        exclude: asyncio.Task | None = None,
    ) -> bool:
        agent_id = id(agent)
        borrowers = self._agent_borrowers.get(agent_id)
        if not borrowers:
            return False
        live = {task for task in borrowers if not task.done()}
        if live:
            self._agent_borrowers[agent_id] = live
        else:
            self._agent_borrowers.pop(agent_id, None)
        return any(task is not exclude for task in live)

    def _schedule_pending_idle_retirement(self, agent_id: int) -> None:
        if agent_id not in self._pending_idle_retirements:
            return
        if agent_id in self._agent_pins or self._agent_borrowers.get(agent_id):
            return
        existing = self._retirement_tasks.get(agent_id)
        if existing is not None and not existing.done():
            return
        try:
            task = asyncio.create_task(
                self._retire_pending_idle_agent(agent_id)
            )
        except RuntimeError:
            return
        self._retirement_tasks[agent_id] = task
        task.add_done_callback(
            lambda completed, aid=agent_id: self._finish_retirement_task(
                aid, completed
            )
        )

    def _finish_retirement_task(
        self,
        agent_id: int,
        task: asyncio.Task,
    ) -> None:
        if self._retirement_tasks.get(agent_id) is task:
            self._retirement_tasks.pop(agent_id, None)
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception(
                "[AgentManager] deferred idle root retirement failed: agent_id=%s",
                agent_id,
            )

    async def _retire_pending_idle_agent(self, agent_id: int) -> None:
        for channel_key, channel_agents in list(self.agents.items()):
            if not isinstance(channel_agents, dict):
                continue
            for cache_key, agent in list(channel_agents.items()):
                if id(agent) != agent_id:
                    continue
                await self._retire_idle_root_agent(
                    channel_key,
                    cache_key,
                    agent,
                    channel_agents,
                )
                return
        self._pending_idle_retirements.discard(agent_id)

    async def _retire_idle_root_agent(
        self,
        channel_key: str,
        cache_key: str,
        agent: "JiuWenSwarm",
        channel_agents: dict[str, "JiuWenSwarm"],
        *,
        exclude_borrower: asyncio.Task | None = None,
    ) -> bool:
        create_lock = self._get_agent_create_lock(channel_key, cache_key)
        async with create_lock:
            return await self._retire_idle_root_agent_locked(
                channel_key,
                cache_key,
                agent,
                channel_agents,
                exclude_borrower=exclude_borrower,
            )

    async def _retire_idle_root_agent_locked(
        self,
        channel_key: str,
        cache_key: str,
        agent: "JiuWenSwarm",
        channel_agents: dict[str, "JiuWenSwarm"],
        *,
        exclude_borrower: asyncio.Task | None = None,
    ) -> bool:
        agent_id = id(agent)
        if (
            self._agent_pins.get(agent_id, 0) > 0
            or self._has_agent_borrowers(agent, exclude=exclude_borrower)
        ):
            self._pending_idle_retirements.add(agent_id)
            return False

        has_runtime = getattr(agent, "has_session_runtime", None)
        if not callable(has_runtime):
            return False
        try:
            if bool(has_runtime()):
                self._pending_idle_retirements.discard(agent_id)
                return False
        except Exception:
            logger.exception(
                "[AgentManager] has_session_runtime failed: cache_key=%s",
                cache_key,
            )
            raise
        if channel_agents.get(cache_key) is not agent:
            self._pending_idle_retirements.discard(agent_id)
            return False

        # Detach before awaiting cleanup so a new request creates a fresh
        # root rather than receiving one that is being torn down.
        channel_agents.pop(cache_key, None)
        channel_params = self._agent_create_params.get(channel_key)
        create_params = None
        if isinstance(channel_params, dict):
            create_params = channel_params.pop(cache_key, None)
        self._agent_last_used.pop(agent_id, None)
        self._pending_idle_retirements.discard(agent_id)
        try:
            await agent.cleanup()
        except Exception:
            logger.exception(
                "[AgentManager] idle root agent cleanup failed: "
                "channel_id=%s cache_key=%s",
                channel_key,
                cache_key,
            )
            restored_agents = self.agents.setdefault(channel_key, channel_agents)
            if cache_key not in restored_agents:
                restored_agents[cache_key] = agent
                if create_params is not None:
                    self._agent_create_params.setdefault(channel_key, {})[
                        cache_key
                    ] = create_params
                # 与另两处回插（LRU 驱逐、cleanup_session_runtime）一致：
                # 补当前时刻时间戳，缺省 0.0 会让失败实例插队到最旧。
                self._agent_last_used[agent_id] = time.monotonic()
            raise
        else:
            logger.info(
                "[AgentManager] idle root agent removed: channel_id=%s cache_key=%s",
                channel_key,
                cache_key,
            )
        if not channel_agents and self.agents.get(channel_key) is channel_agents:
            self.agents.pop(channel_key, None)
        if isinstance(channel_params, dict) and not channel_params:
            self._agent_create_params.pop(channel_key, None)
        return True

    def _ensure_idle_root_sweep_started(self) -> None:
        """Lazily start the periodic per-project idle-root sweep (issue#6787)."""
        if self._idle_root_sweep_interval <= 0:
            return
        task = self._idle_root_sweep_task
        if task is not None and not task.done():
            return
        try:
            # 空上下文创建(CR-10670-02):create_task 拷贝当前上下文,而本方法
            # 由 _create_agent 在请求处理上下文内调用(租户 env overlay 等
            # ContextVar 已绑定)。后台清扫不得继承这些请求级快照——所有
            # ContextVar 读值回落默认,与 session_manager 的 copy_context
            # 显式管理上下文同一原则。
            self._idle_root_sweep_task = contextvars.Context().run(
                asyncio.create_task,
                self._idle_root_sweep_loop(),
                name="agent-idle-root-sweep",
            )
        except RuntimeError:
            # No running loop (sync construction); retry on next creation.
            self._idle_root_sweep_task = None

    async def _idle_root_sweep_loop(self) -> None:
        # CancelledError 属 BaseException,不会被 except Exception 吞掉,
        # 取消(cleanup)自然传播终止循环,无需显式捕获重抛(G.ERR.13)。
        while True:
            await asyncio.sleep(self._idle_root_sweep_interval)
            try:
                retired = await self._sweep_idle_project_roots()
                if retired:
                    logger.info(
                        "[AgentManager] idle root sweep retired %d project root(s)",
                        retired,
                    )
            except Exception:
                logger.exception(
                    "[AgentManager] idle root sweep failed"
                )

    async def _sweep_idle_project_roots(self) -> int:
        """Retire fully idle per-project cached roots across all channels.

        Only cache keys that carry an explicit ``project_dir`` are candidates:
        shared no-project keys (``agent::``) are one per mode/channel and must
        stay warm; per-project roots recreate on demand from disk history.
        """
        retired = 0
        for channel_key, channel_agents in list(self.agents.items()):
            if not isinstance(channel_agents, dict):
                continue
            for cache_key, agent in list(channel_agents.items()):
                if not getattr(agent, "_jiuwenswarm_agent_project_dir", ""):
                    continue
                try:
                    # 先触发该根自己的空闲 adapter TTL 逐出(规则由 adapter
                    # 所有):无后续流量的根也能让过期会话运行时落地释放,
                    # 否则 has_session_runtime 永真、根永远视为忙。
                    evict_fn = getattr(agent, "evict_idle_session_adapters", None)
                    if callable(evict_fn):
                        await evict_fn()
                    if await self._retire_idle_root_agent(
                        channel_key,
                        cache_key,
                        agent,
                        channel_agents,
                    ):
                        retired += 1
                except Exception:
                    logger.exception(
                        "[AgentManager] idle root sweep retire failed: "
                        "channel_id=%s cache_key=%s",
                        channel_key,
                        cache_key,
                    )
        return retired


    @staticmethod
    def _reload_fingerprint(
        config: Any,
        env: Any,
        *,
        agent_topology: Any,
        target_channel_id: str | None,
        target_session_id: str | None,
        reload_scopes: list[str] | None = None,
    ) -> str:
        payload = {
            "config": config,
            "env": env if isinstance(env, dict) else {},
            "agent_topology": agent_topology,
            "target_channel_id": str(target_channel_id or "").strip() or None,
            "target_session_id": str(target_session_id or "").strip() or None,
            "reload_scopes": reload_scopes if reload_scopes is not None else [],
        }
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=repr)

    def _reload_agent_topology(self, target_channel_id: str | None = None) -> dict[str, list[tuple[str, int]]]:
        channel_items = (
            [(target_channel_id, self.agents.get(target_channel_id, {}))]
            if target_channel_id
            else self.agents.items()
        )
        topology: dict[str, list[tuple[str, int]]] = {}
        for channel_id, agents in channel_items:
            if not isinstance(agents, dict):
                topology[str(channel_id)] = []
                continue
            topology[str(channel_id)] = sorted((str(agent_key), id(agent)) for agent_key, agent in agents.items())
        return topology

    def iter_jiuwenswarm_instances(self) -> list["JiuWenSwarm"]:
        """Return initialized agents from the current two-level cache."""
        instances: list["JiuWenSwarm"] = []
        for channel_agents in self.agents.values():
            if not isinstance(channel_agents, dict):
                continue
            instances.extend(
                agent for agent in channel_agents.values() if agent is not None
            )
        return instances

    async def _create_agent(
        self,
        agent_key: str,
        mode: str = "agent",
        config: dict[str, Any] | None = None,
        sub_mode: str = None,
        cache_key: str | None = None,
    ) -> "JiuWenSwarm":
        """创建 Agent 实例.

        Args:
            agent_key: Agent 键（如 "acp" 或 "default"）
            config: 可选配置
            sub_mode: 子模式
        Returns:
            JiuWenSwarm 实例
        """
        from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

        overlay_token = None
        try:
            if self._latest_env_overrides:
                effective_overlay = build_effective_env_overlay(self._latest_env_overrides)
                overlay_token = bind_task_env_overlay(effective_overlay)
            channel_key = _normalize_channel_id(agent_key)
            mode_key = _normalize_mode(mode)
            # 用并轨后的子模式装配实例，和缓存键保持同一套语义。
            sub_mode_key = collapse_plan_sub_mode(mode_key, sub_mode)
            project_dir = _normalize_project_dir((config or {}).get("project_dir"))
            if project_dir:
                config = dict(config or {})
                config["project_dir"] = project_dir
            agent_cache_key = cache_key or _make_agent_cache_key(mode_key, sub_mode_key, project_dir)
            logger.info(
                "[AgentManager] Creating %s agent (mode=%s, sub_mode=%s, project_dir=%s)",
                channel_key,
                mode_key,
                sub_mode_key or None,
                project_dir or None,
            )
            agent = JiuWenSwarm(
                user_workspace_dir=str(self._user_workspace_dir)
                if self._user_workspace_dir is not None
                else None,
                agent_id=self.agent_id,
                service_id=self.service_id,
                skill_manager=await self._get_or_create_skill_manager(),
            )
            setattr(agent, "_env_agent_id", self._env_agent_id)
            setattr(agent, "_env_service_id", self._env_service_id)
            setattr(agent, "_workspace_key", self._workspace_key)
            if self._user_workspace_dir is not None:
                setattr(agent, "_user_workspace_dir", self._user_workspace_dir)
            setter = getattr(agent, "set_personal_context_runtime_enabled", None)
            if callable(setter):
                setter(self._personal_context_runtime_enabled)
            await agent.create_instance(
                config,
                # 传原始 manager 模式（含 'team'）：_ensure_adapter 的严格校验按
                # resolve_adapter_mode 映射后的**实现**比较（team 与 agent 同为
                # DeepAdapter → 放行），且 adapter 保留业务模式标签供无参重建复用
                # （上游 !8472 preserve adapter identity 的设计）。
                mode=mode_key,
                sub_mode=sub_mode_key or None,
                config_base=self._latest_config_base,
            )
            setattr(agent, "_jiuwenswarm_agent_cache_key", agent_cache_key)
            setattr(agent, "_jiuwenswarm_agent_mode", mode_key)
            setattr(agent, "_jiuwenswarm_agent_sub_mode", sub_mode_key)
            setattr(agent, "_jiuwenswarm_agent_project_dir", project_dir)
            self.agents.setdefault(channel_key, {})[agent_cache_key] = agent
            # 首个根创建后再启动周期清扫(懒启动,避免无 agent 时空转)。
            self._ensure_idle_root_sweep_started()
            # 记录创建参数, recreate_agent() 时可原样复用
            self._agent_create_params.setdefault(channel_key, {})[agent_cache_key] = {
                "mode": mode_key,
                "sub_mode": sub_mode_key or None,
                "config": dict(config or {}),
                "cache_key": agent_cache_key,
            }
            logger.info("[AgentManager] %s agent created cache_key=%s", channel_key, agent_cache_key)
            return agent
        finally:
            if overlay_token is not None:
                reset_task_env_overlay(overlay_token)

    async def set_personal_context_runtime_enabled(self, enabled: bool) -> None:
        """Broadcast the Host switch to already cached Agent facades.

        The manager deliberately iterates only existing wrappers.  Toggling
        PersonalContext must not create an Agent or otherwise affect normal
        AgentServer work when the feature is disabled.
        """

        self._personal_context_runtime_enabled = bool(enabled)
        for channel_agents in list(self.agents.values()):
            if not isinstance(channel_agents, dict):
                continue
            for agent in list(channel_agents.values()):
                cancelled: asyncio.CancelledError | None = None
                try:
                    setter = getattr(
                        agent, "set_personal_context_runtime_enabled", None
                    )
                    if callable(setter):
                        setter(self._personal_context_runtime_enabled)
                    refresher = getattr(agent, "refresh_personal_context_rail", None)
                    if callable(refresher):
                        await refresher()
                except asyncio.CancelledError as exc:
                    cancelled = exc
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentManager] PersonalContext Rail refresh failed: %s",
                        type(exc).__name__,
                    )
                if cancelled is not None:
                    raise cancelled

    async def initialize(
        self, channel_id: str = "", extra_config: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """初始化 AgentManager.

        对于 ACP 通道，创建 agent 并返回 capabilities。

        Args:
            channel_id: 通道 ID
            extra_config: 额外配置（如 protocol_version, client_capabilities）

        Returns:
            对于 ACP 通道，返回 capabilities；对于其他通道，返回 None
        """
        channel_key = _normalize_channel_id(channel_id)
        if channel_key == "acp":
            logger.info("[AgentManager] ACP initialize")
            if extra_config:
                client_capabilities = extra_config.get("client_capabilities")
                if isinstance(client_capabilities, dict):
                    self._client_capabilities_by_channel["acp"] = dict(client_capabilities)

            if "acp" in self.agents:
                logger.info("[AgentManager] Resetting ACP agent")
                for agent in self.agents.get("acp", {}).values():
                    self._agent_last_used.pop(id(agent), None)
                    if hasattr(agent, "cleanup"):
                        try:
                            await agent.cleanup()
                        except Exception as e:
                            logger.warning("[AgentManager] ACP agent cleanup failed: %s", e)
                del self.agents["acp"]

            config = _build_acp_agent_config(extra_config)
            await self._create_agent("acp", "code", config)

            return ACP_DEFAULT_CAPABILITIES.copy()
        return None

    async def cancel_all_inflight_work(self, reason: str = "[gateway ws disconnect] ") -> None:
        """Gateway 与 AgentServer 的 WebSocket 断开时：取消所有已创建 Agent 实例上的在途任务。"""
        for modes in list(self.agents.values()):
            for agent in list(modes.values()):
                try:
                    await agent.cancel_inflight_work(reason)
                except Exception:
                    logger.exception("[AgentManager] cancel_inflight_work failed")

    async def _evict_lru_session_agents_if_over_cap(
        self,
        channel_key: str,
        *,
        skip_cache_key: str | None = None,
    ) -> None:
        """Evict least-recently-used idle per-session agents once the pool exceeds the cap.

        Projectless ``web`` sessions get one top-level agent per session (cache
        key ``...:session:<sid>``); a session-create churn that never deletes
        sessions otherwise accumulates these agents without bound. When the live
        count exceeds the cap, evict the least recently borrowed idle ones —
        skipping pinned or borrowed agents and sessions awaiting tool permission —
        until the count drops back to the cap. Mirrors the projectless-session
        retirement in ``cleanup_session_runtime``.
        """
        cap = self._session_agent_max_live
        if cap <= 0:
            return
        channel_agents = self.agents.get(channel_key)
        if not isinstance(channel_agents, dict):
            return

        def _session_key_count() -> int:
            return sum(1 for key in channel_agents if ":session:" in key)

        if _session_key_count() <= cap:
            return

        current = asyncio.current_task()
        ordered = sorted(
            (key for key in channel_agents if ":session:" in key),
            key=lambda key: self._agent_last_used.get(id(channel_agents[key]), 0.0),
        )
        for cache_key in ordered:
            if _session_key_count() <= cap:
                break
            if cache_key == skip_cache_key:
                continue
            agent = channel_agents.get(cache_key)
            if agent is None:
                continue
            if self._agent_pins.get(id(agent), 0):
                continue
            if self._has_agent_borrowers(agent, exclude=current):
                continue
            sid = cache_key.rsplit(":session:", 1)[-1]
            adapter = getattr(agent, "_adapter", None) or agent
            awaiting = getattr(adapter, "_sessions_awaiting_tool_permission", None)
            if isinstance(awaiting, (set, frozenset)) and sid in awaiting:
                continue
            channel_agents.pop(cache_key, None)
            create_params = self._agent_create_params.get(channel_key, {}).pop(
                cache_key, None
            )
            self._agent_last_used.pop(id(agent), None)
            try:
                await agent.cleanup()
                logger.info(
                    "[AgentManager] LRU session agent evicted over cap: "
                    "channel_id=%s cache_key=%s live=%d cap=%d",
                    channel_key,
                    cache_key,
                    _session_key_count(),
                    cap,
                )
            except Exception:
                # 驱逐不持创建锁，cleanup 挂起期间同 session 可能已并发重建
                # 新 Agent：键被占用时丢弃失败实例，绝不覆盖（对齐
                # _retire_tui_agent_if_idle_locked 的既有防护）。
                if cache_key not in channel_agents:
                    channel_agents[cache_key] = agent
                    channel_params = self._agent_create_params.setdefault(
                        channel_key, {}
                    )
                    if create_params is not None and cache_key not in channel_params:
                        channel_params[cache_key] = create_params
                    # 回插时间戳记为当前时刻：缺省会按 0.0 排到最旧，被每个
                    # 超额请求反复选中重试。
                    self._agent_last_used[id(agent)] = time.monotonic()
                else:
                    logger.warning(
                        "[AgentManager] LRU session agent cleanup failed; "
                        "keeping concurrently rebuilt agent: "
                        "channel_id=%s cache_key=%s",
                        channel_key,
                        cache_key,
                    )
                logger.exception(
                    "[AgentManager] LRU session agent cleanup failed: "
                    "channel_id=%s cache_key=%s",
                    channel_key,
                    cache_key,
                )

    async def cleanup_session_runtime(self, *, channel_id: str = "", session_id: str) -> bool:
        """Release in-memory runtime for one session across existing channel agents.

        Iterates every cached agent on the channel and calls its
        ``cleanup_session_runtime(session_id)``. For ``tui`` channel agents that
        become idle after cleanup (no pins, no borrowers, no remaining session
        runtime), the cached root agent itself is retired so short-lived TUI
        processes do not accumulate one root per project. For other channels
        (e.g. ``web``) the same idle retirement applies to roots bound to an
        explicit ``project_dir`` (issue#6787: one root per per-session project
        otherwise accumulates without bound); shared no-project keys stay warm.

        Returns:
            ``True`` if at least one agent reported cleanup, ``False`` when the
            channel has no matching agents or none exposes a cleanup hook.

        Raises:
            RuntimeError: if one or more agents failed to clean up -- an agent's
                ``cleanup_session_runtime`` raised, the post-cleanup
                ``has_session_runtime`` check raised, or runtime was still
                retained after cleanup. Failures are aggregated across all
                agents and raised once after the loop; partial successes are not
                rolled back. Callers needing best-effort semantics must wrap the
                call in try/except.
        """
        sid = str(session_id or "").strip()
        if not sid:
            return False
        channel_key = _normalize_channel_id(channel_id)
        channel_agents = self.agents.get(channel_key, {})
        if not isinstance(channel_agents, dict):
            return False

        cleaned = False
        failed_agents = 0
        for cache_key, agent in list(channel_agents.items()):
            cleanup_fn = getattr(agent, "cleanup_session_runtime", None)
            if not callable(cleanup_fn):
                continue
            try:
                session_cleaned = bool(await cleanup_fn(sid))
                cleaned = session_cleaned or cleaned
            except Exception:
                failed_agents += 1
                logger.exception(
                    "[AgentManager] cleanup_session_runtime failed: channel_id=%s session_id=%s",
                    channel_key,
                    sid,
                )
                continue

            has_runtime = getattr(agent, "has_session_runtime", None)
            try:
                session_retained = bool(has_runtime(sid)) if callable(has_runtime) else False
            except Exception:
                failed_agents += 1
                logger.exception(
                    "[AgentManager] session runtime state check failed: "
                    "channel_id=%s session_id=%s",
                    channel_key,
                    sid,
                )
                continue
            if session_retained:
                failed_agents += 1
                logger.warning(
                    "[AgentManager] session runtime remains after cleanup: "
                    "channel_id=%s session_id=%s cache_key=%s",
                    channel_key,
                    sid,
                    cache_key,
                )
                continue

            if cache_key.endswith(f":session:{sid}") and channel_agents.get(cache_key) is agent:
                if not self._agent_pins.get(id(agent), 0) and not self._has_agent_borrowers(
                    agent, exclude=asyncio.current_task(),
                ):
                    channel_agents.pop(cache_key, None)
                    create_params = self._agent_create_params.get(channel_key, {}).pop(cache_key, None)
                    # 与 _evict_lru_session_agents_if_over_cap 保持一致：移除
                    # agent 的所有路径都要清掉 LRU 时间戳，否则 stale 条目随
                    # 会话删除累积，且 id() 复用会让新 agent 继承旧时间戳。
                    self._agent_last_used.pop(id(agent), None)
                    try:
                        await agent.cleanup()
                    except Exception:
                        # 与 LRU 驱逐回插同样的并发防护：cleanup 挂起期间
                        # 同 session 可能已重建新 Agent，键被占用时不覆盖。
                        if cache_key not in channel_agents:
                            channel_agents[cache_key] = agent
                            channel_params = self._agent_create_params.setdefault(
                                channel_key, {}
                            )
                            if create_params is not None and cache_key not in channel_params:
                                channel_params[cache_key] = create_params
                            self._agent_last_used[id(agent)] = time.monotonic()
                        failed_agents += 1
                        logger.exception(
                            "[AgentManager] projectless session agent cleanup failed: "
                            "channel_id=%s session_id=%s", channel_key, sid,
                        )
                    continue

            # 会话运行时已清空的根实例若不再承载其它会话则退役:
            # - tui: 沿用既有行为(短生命周期 TUI 进程根全部回收);
            # - 其它通道(web 等): 仅回收带显式 project_dir 的逐项目根
            #   (issue#6787: Web 逐会话项目根会随会话数无限累积直至 OOM);
            #   共享无项目键(如 ``agent::``)每 mode 仅一条,保持常驻。
            #   (无项目逐会话 ``:session:`` 键由上方分支与 LRU 上限管理。)
            if channel_key != "tui" and not getattr(
                agent, "_jiuwenswarm_agent_project_dir", ""
            ):
                continue
            try:
                await self._retire_idle_root_agent(
                    channel_key,
                    cache_key,
                    agent,
                    channel_agents,
                    exclude_borrower=asyncio.current_task(),
                )
            except Exception:
                failed_agents += 1
                continue

        if not channel_agents and self.agents.get(channel_key) is channel_agents:
            self.agents.pop(channel_key, None)
        channel_params = self._agent_create_params.get(channel_key)
        if isinstance(channel_params, dict) and not channel_params:
            self._agent_create_params.pop(channel_key, None)
        if failed_agents:
            raise RuntimeError(
                "cleanup_session_runtime failed for "
                f"{failed_agents} agent(s): channel_id={channel_key} "
                f"session_id={sid}"
            )
        return cleaned

    async def release_subagent_runtime_for_session(
        self,
        *,
        channel_id: str | None,
        session_id: str,
        reason: str = "session_deleted",
    ) -> bool:
        """Release subagent control owned by the channel's existing Agent."""
        agent = self.get_agent_for_session_nowait(channel_id or "", session_id)
        if agent is None:
            # 删除时 session runtime 可能已释放，仍需定位会话专属根实例。
            channel_agents = self.agents.get(_normalize_channel_id(channel_id or ""), {})
            agent = next(
                (candidate for key, candidate in channel_agents.items()
                 if key.endswith(f":session:{session_id}")),
                None,
            )
        if agent is None:
            agent = self.get_agent_nowait(channel_id=channel_id or "")
        adapter = getattr(agent, "_adapter", None) if agent is not None else None
        release_runtime = getattr(adapter, "release_subagent_runtime_for_session", None)
        if not callable(release_runtime):
            return False
        await release_runtime(session_id, reason=reason)
        return True

    def get_client_capabilities(self, channel_id: str = "") -> dict[str, Any]:
        channel_key = str(channel_id or "").strip()
        caps = self._client_capabilities_by_channel.get(channel_key)
        return dict(caps) if isinstance(caps, dict) else {}

    async def create_session(self, channel_id: str = "", session_id: str | None = None) -> str:
        """创建会话.

        Args:
            channel_id: 通道 ID

        Returns:
            会话 ID
        """
        explicit_session_id = str(session_id or "").strip()
        if explicit_session_id:
            logger.info("[AgentManager] session ensured: channel_id=%s session_id=%s", channel_id, explicit_session_id)
            return explicit_session_id
        channel_key = _normalize_channel_id(channel_id)
        session_prefix = _session_id_prefix_for_channel(channel_id)
        session_id = (
            f"{session_prefix}_{int(time.time() * 1000):x}_"
            f"{uuid.uuid4().hex[:12]}"
        )
        logger.info(
            "[AgentManager] session id allocated: channel_id=%s session_id=%s",
            channel_key,
            session_id,
        )
        return session_id

    async def sync_prewarm_channels(
        self,
        enabled_channels: list[str],
        *,
        config: Any | None = None,
        env: Any = None,
    ) -> dict[str, int]:
        return await self.warm_pool.sync(
            enabled_channels,
            config=(
                config
                if config is not None
                else self._latest_effective_config or get_config()
            ),
            env=env if env is not None else self._latest_env_overrides,
        )

    async def claim_prewarmed_session(
        self,
        *,
        channel_id: str,
        project_id: str,
        project_dir: str | None,
        work_mode: str,
        is_swarm: bool,
        adapter_mode: str = "agent",
        prewarm_eligible: bool = True,
        create_token: str | None = None,
    ):
        token = str(create_token or "").strip()
        key = self.warm_pool.make_key(
            channel_id=channel_id,
            project_id=project_id,
            project_dir=project_dir,
            work_mode=work_mode,
            is_swarm=is_swarm,
            adapter_mode=adapter_mode,
        )
        create_signature = (key, bool(prewarm_eligible))
        token_key = (key.channel_id, token)
        async with self._session_create_token_lock:
            if token:
                existing = self._session_create_tokens.get(token_key)
                if existing is not None:
                    existing_key, claim = existing
                    if existing_key != create_signature:
                        raise ValueError(
                            "create_token was already used with different session parameters"
                        )
                    return claim
            if prewarm_eligible and not is_swarm:
                claim = await self.warm_pool.claim(key)
            else:
                from jiuwenswarm.server.runtime.agent_warm_pool import WarmClaim

                claim = WarmClaim(
                    await self.create_session(channel_id=channel_id),
                    False,
                    "bypassed",
                )
            if token:
                # 容量帽而非消费式弹出:幂等窗口必须覆盖「ack 丢失/超时后的
                # 同 token 重投」(网关接口契约),而会话激活发生在回 ack 之前,
                # 激活即弹会令重投生成重复会话。FIFO 逐最旧保证内存有界
                # (issue#5240 残余 + MR#8528 检视)。
                if len(self._session_create_tokens) >= self._session_create_tokens_max:
                    self._session_create_tokens.pop(
                        next(iter(self._session_create_tokens)), None
                    )
                self._session_create_tokens[token_key] = (create_signature, claim)
            return claim

    async def wait_for_session_prewarm(self, session_id: str | None) -> None:
        if session_id:
            await self.warm_pool.wait_for_session(session_id)

    async def begin_foreground_chat(self) -> None:
        await self.warm_pool.begin_foreground()

    async def end_foreground_chat(self) -> None:
        await self.warm_pool.end_foreground()

    def activate_session_prewarm(self, session_id: str | None) -> None:
        """Mark a claimed prewarm workspace as a normal persisted session."""
        if session_id:
            self.warm_pool.clear_marker(session_id)

    async def release_session_prewarm_claim(self, session_id: str | None) -> None:
        if session_id:
            await self.warm_pool.release_claim_pin(session_id)

    async def get_agent(
            self,
            channel_id: str = "",
            mode: str = "agent",
            project_dir: str = None,
            sub_mode: str = None,
            request: Any | None = None,
            session_id: str | None = None,
    ) -> "JiuWenSwarm | None":
        """获取 Agent 实例（自动创建）.

        如果 agent 不存在，会自动创建（仅用于非 ACP 场景）。

        Args:
            channel_id: 通道 ID
            mode: 每个模式对应的实例
            project_dir: user project dir (e.g. trusted_dirs[0])
            sub_mode: 子模式
            request: 可选 AgentRequest，企业版用于模型策略 routing 上下文

        Returns:
            JiuWenSwarm | None: Agent 实例
        """
        channel_key = _normalize_channel_id(channel_id)
        mode_key = _normalize_mode(mode)
        sub_mode_key = collapse_plan_sub_mode(mode_key, sub_mode)
        project_key = _normalize_project_dir(project_dir)
        cache_key = _make_agent_cache_key(mode_key, sub_mode_key, project_key)
        # 无项目目录的会话有独立任务路径；Agent/rail/prompt builder 不能跨会话复用。
        if not project_key and mode_key in {"agent", "code"} and session_id:
            cache_key = f"{cache_key}:session:{session_id}"
        # Enforce the live per-session agent cap before growing the pool. Runs
        # before the per-key create lock so eviction never holds a create lock,
        # and skips the requested key so a cache hit cannot evict itself.
        await self._evict_lru_session_agents_if_over_cap(
            channel_key,
            skip_cache_key=cache_key,
        )
        channel_agents = self.agents.get(channel_key, {})
        if cache_key in channel_agents:
            return self._borrow_agent(channel_agents[cache_key])

        create_lock = self._get_agent_create_lock(channel_key, cache_key)
        async with create_lock:
            existing = self.agents.get(channel_key, {}).get(cache_key)
            if existing is not None:
                return self._borrow_agent(existing)

            config = {}
            if project_key:
                config["project_dir"] = project_key
            if channel_key == "acp":
                config = {
                    **config,
                    **_build_acp_agent_config()
                }
            # 企业版：创建 agent 时附带完整 request，供 create_instance 加载企业配置
            if request is not None and is_enterprise():
                config = {**config, "request": request}
            agent = await self._create_agent(
                channel_key,
                mode_key,
                config,
                sub_mode_key or None,
                cache_key=cache_key,
            )
            return self._borrow_agent(agent)

    def get_agent_for_session_nowait(
        self,
        channel_id: str,
        session_id: str,
    ) -> "JiuWenSwarm | None":
        """Return the cached channel agent that owns ``session_id`` runtime."""
        sid = str(session_id or "").strip()
        if not sid:
            return None

        channel_key = _normalize_channel_id(channel_id)
        channel_agents = self.agents.get(channel_key, {})
        if not isinstance(channel_agents, dict):
            return None

        for cache_key, agent in channel_agents.items():
            try:
                if self._agent_owns_session(agent, sid):
                    return self._borrow_agent(agent)
            except Exception:
                logger.exception(
                    "[AgentManager] session runtime lookup failed: "
                    "channel_id=%s session_id=%s cache_key=%s",
                    channel_key,
                    sid,
                    cache_key,
                )
        return None

    @staticmethod
    def _agent_owns_session(agent: Any, session_id: str) -> bool:
        """Whether this swarm still holds the session adapter / pause for ``session_id``."""
        sid = str(session_id or "").strip()
        if not sid or agent is None:
            return False
        has_runtime = getattr(agent, "has_session_runtime", None)
        if callable(has_runtime):
            try:
                if has_runtime(sid):
                    return True
            except Exception:
                logger.debug(
                    "[AgentManager] has_session_runtime failed session_id=%s",
                    sid,
                    exc_info=True,
                )
        adapter = getattr(agent, "_adapter", None)
        if adapter is None:
            adapter = agent
        awaiting = getattr(adapter, "_sessions_awaiting_tool_permission", None)
        if isinstance(awaiting, set) and sid in awaiting:
            return True
        session_adapters = getattr(adapter, "_session_adapters", None)
        if isinstance(session_adapters, dict) and sid in session_adapters:
            return True
        for candidate in (
            adapter,
            *(session_adapters.values() if isinstance(session_adapters, dict) else ()),
        ):
            if candidate is None:
                continue
            for session_attr in ("_interaction_session", "_loop_session"):
                session = getattr(getattr(candidate, "_instance", None), session_attr, None)
                if session is None:
                    continue
                sid_attr = getattr(session, "session_id", None)
                try:
                    bound = str(sid_attr() if callable(sid_attr) else (sid_attr or "")).strip()
                except Exception:
                    bound = ""
                if bound == sid:
                    return True
        return False

    @staticmethod
    def _adapter_interaction_session_id(adapter: Any) -> str:
        instance = getattr(adapter, "_instance", None)
        if instance is None:
            return ""
        for session_attr in ("_interaction_session", "_loop_session"):
            session = getattr(instance, session_attr, None)
            if session is None:
                continue
            sid_attr = getattr(session, "session_id", None)
            try:
                bound = str(sid_attr() if callable(sid_attr) else (sid_attr or "")).strip()
            except Exception:
                bound = ""
            if bound:
                return bound
        return ""

    @classmethod
    def _agent_interrupt_resume_rank(
        cls,
        agent: Any,
        session_id: str,
    ) -> tuple[int, float] | None:
        """Rank an agent for HITL resume. None means it is not holding this pause.

        ``(2, last_used)`` = in-memory paused tool for this session.
        ``(1, last_used)`` = awaiting-permission flag only (interrupt may be on disk).
        A prior cron owner that merely still has session runtime is not a candidate:
        follow-up approvals must return to the agent that just raised the card.
        """
        sid = str(session_id or "").strip()
        if not sid or agent is None:
            return None
        live = False
        awaiting = False
        last_used = 0.0
        root = getattr(agent, "_adapter", None) or agent
        adapters: list[Any] = [root]
        children = getattr(root, "_session_adapters", None)
        if isinstance(children, dict):
            adapters.extend(child for child in children.values() if child is not None)
        for adapter in adapters:
            parent = adapter
            if getattr(adapter, "_is_session_scoped_adapter", False):
                parent = getattr(adapter, "_session_parent_adapter", None) or adapter
            awaiting_set = getattr(parent, "_sessions_awaiting_tool_permission", None)
            if isinstance(awaiting_set, set) and sid in awaiting_set:
                awaiting = True
            used_map = getattr(parent, "_session_adapter_last_used", None)
            if isinstance(used_map, dict):
                try:
                    last_used = max(last_used, float(used_map.get(sid, 0.0) or 0.0))
                except (TypeError, ValueError):
                    pass
            if cls._adapter_interaction_session_id(adapter) != sid:
                continue
            read_state = getattr(adapter, "_read_session_interrupt_state", None)
            if not callable(read_state):
                continue
            try:
                if read_state() is not None:
                    live = True
            except Exception:
                logger.debug(
                    "[AgentManager] interrupt state read failed session_id=%s",
                    sid,
                    exc_info=True,
                )
        if live:
            return (2, last_used)
        if awaiting:
            return (1, last_used)
        return None

    def iter_interrupt_resume_candidates_nowait(
        self,
        session_id: str,
    ) -> list[tuple[tuple[int, float], Any]]:
        """Agents that currently hold this session's pause, best rank last-compared by caller."""
        sid = str(session_id or "").strip()
        if not sid:
            return []
        found: list[tuple[tuple[int, float], Any]] = []
        for _channel_key, channel_agents in list(self.agents.items()):
            if not isinstance(channel_agents, dict):
                continue
            for _cache_key, agent in channel_agents.items():
                try:
                    rank = self._agent_interrupt_resume_rank(agent, sid)
                except Exception:
                    logger.exception(
                        "[AgentManager] interrupt resume rank failed session_id=%s",
                        sid,
                    )
                    continue
                if rank is None:
                    continue
                found.append((rank, self._borrow_agent(agent)))
        return found

    def find_agent_for_interrupt_resume_nowait(self, session_id: str) -> "JiuWenSwarm | None":
        """Prefer a live paused tool over a stale session owner."""
        best_rank: tuple[int, float] | None = None
        best: Any = None
        for rank, agent in self.iter_interrupt_resume_candidates_nowait(session_id):
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best = agent
        return best

    def find_agent_for_session_nowait(self, session_id: str) -> "JiuWenSwarm | None":
        """Find any cached agent that already owns ``session_id`` (any channel/key)."""
        sid = str(session_id or "").strip()
        if not sid:
            return None
        for channel_key, channel_agents in list(self.agents.items()):
            if not isinstance(channel_agents, dict):
                continue
            for cache_key, agent in channel_agents.items():
                try:
                    if self._agent_owns_session(agent, sid):
                        return self._borrow_agent(agent)
                except Exception:
                    logger.exception(
                        "[AgentManager] session runtime scan failed: "
                        "channel_id=%s session_id=%s cache_key=%s",
                        channel_key,
                        sid,
                        cache_key,
                    )
        return None

    async def _get_agent_for_request(self, request: Any) -> "JiuWenSwarm | None":
        """Pick the Agent that should handle this request.

        Scheme A:
        - Plain follow-up (incl. cron_*): ``request.channel_id`` (usually web).
        - Interrupt resume: reuse whoever still owns the pause (web or ``__cron__``);
          cron_* with no live owner falls back to ``get_agent(__cron__)``.
        """
        mode, sub_mode, project_dir = self._agent_lookup_from_request(request)
        session_id = str(getattr(request, "session_id", "") or "").strip()
        if _is_interrupt_resume_request(request):
            # 只回到「还挂着这次 pause」的实例。旧 __cron__ 若只是仍占着
            # session runtime、但没有这条暂停命令，不能拿来续跑。
            owned = self.find_agent_for_interrupt_resume_nowait(session_id)
            if owned is not None:
                bind_request_to_session_owner(request, owned)
                logger.info(
                    "[AgentManager] interrupt resume reuse session owner: "
                    "session_id=%s channel_id=%s source=%s",
                    session_id,
                    getattr(owned, "_jiuwenswarm_agent_channel_id", None)
                    or getattr(owned, "channel_id", None)
                    or "-",
                    (getattr(request, "params", None) or {}).get("source")
                    if isinstance(getattr(request, "params", None), dict)
                    else None,
                )
                return owned
            channel_id = _cron_permission_resume_channel(request)
            if _is_cron_session_request(request):
                logger.warning(
                    "[AgentManager] interrupt resume has no live session owner; "
                    "fallback get_agent(%s) session_id=%s project_dir=%s",
                    channel_id,
                    session_id,
                    project_dir,
                )
            return await self.get_agent(
                channel_id=channel_id,
                mode=mode,
                project_dir=project_dir,
                sub_mode=sub_mode,
                request=request if is_enterprise() else None,
                session_id=session_id,
            )
        channel_id = str(getattr(request, "channel_id", "") or "")
        return await self.get_agent(
            channel_id=channel_id,
            mode=mode,
            project_dir=project_dir,
            sub_mode=sub_mode,
            request=request if is_enterprise() else None,
            session_id=session_id,
        )

    def get_agent_nowait(
        self,
        channel_id: str = "",
        mode: str | None = None,
        project_dir: str | None = None,
        sub_mode: str | None = None,
    ) -> "JiuWenSwarm | None":
        """获取 Agent 实例（同步，不自动创建）.

        Args:
            channel_id: 通道 ID

        Returns:
            JiuWenSwarm | None: Agent 实例，如果不存在则返回 None
        """
        channel_key = _normalize_channel_id(channel_id)
        channel_agents = self.agents.get(channel_key, {})
        if not isinstance(channel_agents, dict):
            return None

        if mode is not None or project_dir is not None or sub_mode is not None:
            cache_key = _make_agent_cache_key(mode, sub_mode, project_dir)
            agent = channel_agents.get(cache_key)
            if agent is not None:
                return self._borrow_agent(agent)

        requested_mode = _normalize_mode(mode) if mode is not None else ""
        requested_sub_mode = (
            collapse_plan_sub_mode(mode, sub_mode) if sub_mode is not None else ""
        )
        requested_project_dir = _normalize_project_dir(project_dir) if project_dir is not None else ""
        for agent in channel_agents.values():
            if requested_mode and getattr(agent, "_jiuwenswarm_agent_mode", "") != requested_mode:
                continue
            if requested_sub_mode and getattr(agent, "_jiuwenswarm_agent_sub_mode", "") != requested_sub_mode:
                continue
            if requested_project_dir and getattr(agent, "_jiuwenswarm_agent_project_dir", "") != requested_project_dir:
                continue
            return self._borrow_agent(agent)

        if mode is None and project_dir is None and sub_mode is None:
            for agent in channel_agents.values():
                if getattr(agent, "_jiuwenswarm_agent_mode", "") == "agent":
                    return self._borrow_agent(agent)
            agent = next(iter(channel_agents.values()), None)
            return self._borrow_agent(agent) if agent is not None else None
        return None

    async def broadcast_package_change_to_single_agents(
        self,
        package_id: str,
        config_path: str,
        operation: str,
        channel_id: str | None = None,
        skip_instance: Any | None = None,
    ) -> None:
        """Broadcast package change to single-agent (agent mode) instances only.

        This ensures deactivation affects all relevant agent instances, not just the current one.
        Does NOT affect team mode agents.

        Args:
            package_id: The package ID being activated/deactivated.
            config_path: Absolute path to harness_config.yaml.
            operation: "activate" or "deactivate".
            channel_id: Optional channel ID to limit broadcast scope.
            skip_instance: Optional agent instance to skip (already processed by caller).
        """
        # plan / fast 已合并为单一 agent；agent.fast / agent.plan 作为历史 token 仍兼容匹配。
        target_modes = {"agent", "agent.fast", "agent.plan"}

        for channel_key, channel_agents in self.agents.items():
            # Limit to specific channel if provided
            if channel_id and channel_key != _normalize_channel_id(channel_id):
                continue

            for cache_key, agent in channel_agents.items():
                # Parse mode from cache_key: "mode:sub_mode:project"
                mode = cache_key.split(":")[0] if ":" in cache_key else ""
                if mode not in target_modes:
                    continue  # Skip team and other modes

                instance = await agent.ensure_instance()
                if instance is None:
                    continue

                fanout = getattr(
                    agent,
                    "apply_package_change_to_session_adapters",
                    None,
                )
                if callable(fanout):
                    try:
                        await fanout(operation, config_path)
                    except Exception as exc:
                        logger.warning(
                            "[AgentManager] session-adapter fanout failed for "
                            "package %s on agent %s: %s",
                            package_id,
                            cache_key,
                            exc,
                        )

                # Skip the instance that was already processed by the caller
                if skip_instance is not None and instance is skip_instance:
                    logger.debug(
                        "[AgentManager] Skipping already processed agent %s for package %s",
                        cache_key,
                        package_id,
                    )
                    continue

                try:
                    if operation == "deactivate":
                        await instance.unload_harness_config(config_path)
                        logger.info(
                            "[AgentManager] Unloaded package %s from agent %s (channel=%s)",
                            package_id,
                            cache_key,
                            channel_key,
                        )
                    elif operation == "activate":
                        await instance.load_harness_config(config_path)
                        logger.info(
                            "[AgentManager] Loaded package %s to agent %s (channel=%s)",
                            package_id,
                            cache_key,
                            channel_key,
                        )
                except Exception as exc:
                    logger.warning(
                        "[AgentManager] Failed to %s package %s on agent %s: %s",
                        operation,
                        package_id,
                        cache_key,
                        exc,
                    )

    def is_working(self) -> bool:
        """True when any managed agent reports in-flight work."""
        for agents in self.agents.values():
            if not isinstance(agents, dict):
                continue
            for agent in agents.values():
                checker = getattr(agent, "is_working", None)
                if callable(checker):
                    try:
                        if checker():
                            return True
                    except Exception:
                        logger.warning(
                            "[AgentManager] is_working checker failed; treating as not working",
                            exc_info=True,
                        )
        return False

    async def reload_agents_config(
        self,
        config,
        env,
        *,
        target_channel_id: str | None = None,
        target_session_id: str | None = None,
        reload_scopes: set[str] | None = None,
        reload_trace_id: str | None = None,
    ) -> ReloadAggregateResult:
        """reload agent config.

        使用 ``self._reload_lock`` 串行化, 避免高频触发(如批量 MCP 增删)时多个
        reload 并发叠加, 同时重建大量 agent 实例导致内存暴涨被 OOM kill.

        Env is staged into tip bags; ``promote_staged_env`` runs only when idle so
        in-flight requests keep reading the previous tip (or a sealed overlay).

        ``reload_scopes`` 含 ``"model"`` 时, 模型配置属于所有 channel 共享的
        全局配置段, 此时忽略 ``target_channel_id`` 的窄化, fan-out 到全部
        channel——否则 web 保存模型后只有 web 通道被热更新, IM 长连接通道
        (xiaoyi 等)的 session adapter 会继续用旧错误模型, 直到用户手动
        /new_session 才恢复.
        """
        aggregate = ReloadAggregateResult()
        async with self._reload_lock:
            if reload_trace_id:
                self._last_reload_trace_id = reload_trace_id
            self._latest_env_overrides = dict(env) if isinstance(env, dict) else {}

            # 推断多模态环境变量移除并应用
            previous_env = self._latest_env_snapshot
            multimodal_removals = infer_multimodal_env_removals(
                previous_env, self._latest_env_overrides,
            )
            if multimodal_removals:
                apply_env_removals(multimodal_removals)
            sync_multimodal_env_omission_state(
                multimodal_removals, self._latest_env_overrides,
            )

            # 更新 env snapshot
            self._latest_env_snapshot = merge_reload_env_snapshot(
                previous_env, self._latest_env_overrides,
            )

            # Stage tip only; promote when idle (in-flight tasks keep old tip).
            stage_env_overrides(self._latest_env_overrides)

            target_channel = str(target_channel_id or "").strip() or None
            target_session = str(target_session_id or "").strip() or None
            # model 是全局共享配置: 变更时必须广播到所有 channel, 否则非触发
            # 通道(如 IM 长连接 xiaoyi)的 agent 不会收到热更新, 旧模型残留。
            scope_set = set(reload_scopes) if reload_scopes else set()
            model_scope = "model" in scope_set
            effective_target_channel = None if model_scope else target_channel
            if target_channel and model_scope:
                logger.info(
                    "[AgentManager] model config changed via channel=%s; fan-out reload "
                    "to all channels (model is global)",
                    target_channel,
                )
            effective_config = config
            if effective_config is None:
                try:
                    effective_config = get_config()
                except Exception:
                    effective_config = None
            previous_config = self._latest_config_base
            if isinstance(effective_config, dict):
                effective_config = coalesce_config_skill_envs(effective_config, previous_config)
            fingerprint = self._reload_fingerprint(
                effective_config,
                self._latest_env_overrides,
                agent_topology=self._reload_agent_topology(effective_target_channel),
                target_channel_id=effective_target_channel,
                target_session_id=target_session,
                reload_scopes=sorted(scope_set) if scope_set else None,
            )
            if fingerprint == self._last_reload_fingerprint:
                logger.info(
                    "[AgentManager] reload agent config skipped: unchanged scope/config/env "
                    "(channel=%s session=%s)",
                    effective_target_channel or "*",
                    target_session or "*",
                )
                return aggregate
            channel_items = (
                [(effective_target_channel, self.agents.get(effective_target_channel, {}))]
                if effective_target_channel
                else list(self.agents.items())
            )
            reload_completed = True

            for channel_id, agents in channel_items:
                if not isinstance(agents, dict):
                    reload_completed = False
                    logger.warning(
                        "[AgentManager] unexpected agents entry for channel %s: %r",
                        channel_id,
                        type(agents),
                    )
                    continue
                for agent_key, agent in list(agents.items()):
                    reload_kwargs = {
                        "config_base": effective_config,
                        "env_overrides": self._latest_env_overrides,
                    }
                    if target_session:
                        reload_kwargs["target_session_id"] = target_session
                    try:
                        result = await agent.reload_agent_config(**reload_kwargs)
                        if isinstance(result, ReloadResult):
                            aggregate.merge(
                                result,
                                session_key=f"{channel_id}:{agent_key}",
                            )
                        else:
                            aggregate.applied += 1
                    except Exception as exc:
                        reload_completed = False
                        logger.exception(
                            "[AgentManager] reload_agent_config failed: channel=%s agent=%s",
                            channel_id,
                            agent_key,
                        )
                        aggregate.failed.append(
                            {
                                "session": f"{channel_id}:{agent_key}",
                                "error": str(exc),
                            }
                        )
                ns_token = bind_agent_env_ns(self.env_service_id, self.env_agent_id)
                try:
                    team_config = effective_config if isinstance(effective_config, dict) else get_config()
                    await get_team_manager(channel_id).update_evolution_config(team_config, session_id=target_session)
                except Exception as exc:
                    reload_completed = False
                    logger.warning(
                        "[AgentManager] team evolution config hot-update failed: channel=%s error=%s",
                        channel_id,
                        exc,
                    )
                finally:
                    reset_agent_env_ns(ns_token)
                logger.info(f"channel {channel_id} reload agent config success.")
            idle = not self.is_working()
            if idle:
                promote_staged_env()
            else:
                logger.info(
                    "[AgentManager] promote_staged_env deferred (agents working); "
                    "trace=%s",
                    self._last_reload_trace_id or "unknown",
                )
            if reload_completed:
                self._last_reload_fingerprint = fingerprint
                if isinstance(effective_config, dict):
                    self._latest_effective_config = dict(effective_config)
                    self._latest_config_base = dict(effective_config)
                asyncio.create_task(
                    self.warm_pool.refresh(
                        config=effective_config,
                        env=self._latest_env_overrides,
                    ),
                    name="agent-prewarm-config-refresh",
                )
            # 模型配置变更时, 关闭已被删除/改掉凭证的旧 LLM 连接 (增量关闭)。
            if model_scope:
                await self._evict_stale_llm_clients(effective_config)
        return aggregate

    async def apply_sync_config(
        self,
        config: dict[str, Any],
        env: dict[str, Any],
    ) -> ReloadAggregateResult:
        """Apply sync_agents_configs write-through config/env to live adapters."""
        previous_config = self._latest_config_base
        config = coalesce_config_skill_envs(config, previous_config)
        self._latest_config_base = config
        self._latest_env_overrides = seal_env_mapping(env)
        replace_active_env(
            env,
            service_id=self.env_service_id,
            agent_id=self.env_agent_id,
            clear_staged=True,
        )

        aggregate = ReloadAggregateResult()
        # Catalog sync bypasses reload_agents_config. A pooled team can outlive its adapter.
        team_manager = peek_team_manager()
        if team_manager is not None:
            ns_token = bind_agent_env_ns(self.env_service_id, self.env_agent_id)
            try:
                team_manager.update_leader_evolution_triggers(config, catalog_sync=True)
            except Exception as exc:
                logger.warning(
                    "[AgentManager] team evolution policy sync failed: service=%s agent=%s error=%s",
                    self.env_service_id, self.env_agent_id, exc,
                )
                aggregate.failed.append({"session": "", "error": f"Team evolution policy sync failed: {exc}"})
            finally:
                reset_agent_env_ns(ns_token)

        for channel_id, channel_agents in self.agents.items():
            if not isinstance(channel_agents, dict):
                continue
            for cache_key, agent in channel_agents.items():
                session_key = f"{channel_id}:{cache_key}"
                try:
                    if agent.is_working():
                        ensure_fn = getattr(agent, "ensure_adapter", None)
                        adapter = ensure_fn() if callable(ensure_fn) else None
                        queue_fn = getattr(adapter, "queue_pending_reload", None) if adapter else None
                        if callable(queue_fn):
                            queue_fn(config, env)
                            aggregate.deferred += 1
                            continue
                    ensure_fn = getattr(agent, "ensure_adapter", None)
                    adapter = ensure_fn() if callable(ensure_fn) else None
                    reload_fn = getattr(adapter, "reload_agent_config", None) if adapter else None
                    if callable(reload_fn):
                        result = await reload_fn(
                            config,
                            env,
                            _force_apply=True,
                        )
                    else:
                        result = await agent.reload_agent_config(
                            config_base=config,
                            env_overrides=env,
                        )
                    if isinstance(result, ReloadResult):
                        aggregate.merge(result, session_key=session_key)
                    else:
                        aggregate.applied += 1
                except Exception as exc:
                    logger.exception(
                        "[AgentManager] apply_sync_config failed for adapter"
                    )
                    aggregate.failed.append({"session": session_key, "error": str(exc)})

        try:
            from jiuwenswarm.agents.harness.common.tools.browser_tools import (
                notify_browser_runtime_after_reload,
            )

            notify_browser_runtime_after_reload(
                idle=not self.is_working(),
                service_id=self.env_service_id,
                agent_id=self.env_agent_id,
            )
        except Exception:
            logger.exception(
                "[AgentManager] browser runtime sync-config notify failed"
            )
        return aggregate

    async def _evict_stale_llm_clients(self, effective_config: Any) -> None:
        """模型热更新后, 关闭"已从 models.defaults 删除/改掉凭证"的 LLM 连接。

        agent-core 的 HTTP client 缓存是进程级、被所有组件共享的, 因此这里只做
        **增量关闭**(上次默认集 - 本次默认集), 绝不碰其它组件仍在使用的连接。
        被删除/更新的模型即使有在途调用也会立即断开——用户既然不再使用它, 就不该
        让它继续偷偷消耗 token。被误伤的连接(若有)也会在下次调用时自愈重建。

        注意: 进程启动后的第一次模型变更, 因无历史快照, 只登记不关闭; 之后的变更
        才做真正的 diff 关闭。
        """
        try:
            from openjiuwen.core.foundation.llm import ModelClientConfig
            from openjiuwen.core.foundation.llm.model_clients.openai_model_client import (
                OpenAIModelClient,
            )
            from openjiuwen.core.foundation.llm.model_clients.anthropic_model_client import (
                AnthropicModelClient,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgentManager] LLM client evict skipped (import failed): %s", exc)
            return

        def _diff_key(cfg: Any) -> tuple:
            return (str(cfg.client_provider), cfg.api_key, cfg.api_base, cfg.verify_ssl, cfg.ssl_cert)

        new_configs: dict[tuple, Any] = {}
        try:
            entries = get_default_models(effective_config if isinstance(effective_config, dict) else None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[AgentManager] build live model configs failed: %s", exc)
            return
        for entry in entries or []:
            mcc = (entry or {}).get("model_client_config") or {}
            mcc_fields = {k: v for k, v in mcc.items() if k != "model_name"}
            if not mcc_fields.get("client_provider"):
                mcc_fields["client_provider"] = "OpenAI"
            try:
                cfg = ModelClientConfig(**mcc_fields)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentManager] skip invalid model config during evict: %s", exc)
                continue
            new_configs[_diff_key(cfg)] = cfg

        removed = [cfg for key, cfg in self._last_model_conn_configs.items() if key not in new_configs]
        self._last_model_conn_configs = new_configs
        if not removed:
            return
        for client_cls in (OpenAIModelClient, AnthropicModelClient):
            try:
                await client_cls.aclose_connections(removed)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[AgentManager] %s.aclose_connections failed: %s", client_cls.__name__, exc)

    async def recreate_agent(self, channel_id: str, *, immediate: bool = True) -> None:
        """重建指定 channel 的所有 agent 实例.

        用于 ``/sandbox enable/disable`` 等需要重新构建 ``SysOperationCard`` 的场景.
        步骤:
        1. 备份现有 (mode -> create_params) 映射;
        2. cleanup 并删除现有 agent 实例;
        3. 若 ``immediate=True``, 依据备份的参数立即重新调用 ``_create_agent()``,
           使新的 SysOperation 生效不必等到下次 ``get_agent()``;
           ``immediate=False`` 则按原行为, 下次 ``get_agent()`` 时再重建.

        Args:
            channel_id: 通道 ID.
            immediate: 是否立即重建 (默认 True).
        """
        channel_key = channel_id or "default"
        agents = self.agents.get(channel_key)
        if not agents:
            logger.info(
                "[AgentManager] recreate_agent: no active agent on channel %s, skip",
                channel_key,
            )
            return

        # 1. 备份 (mode -> create_params)
        existing_modes = list(agents.keys())
        backup_params: dict[str, dict[str, Any]] = {}
        channel_params = self._agent_create_params.get(channel_key) or {}
        for mode_key in existing_modes:
            params = channel_params.get(mode_key)
            if params is None:
                # 未记录创建参数 (理论上 _create_agent 一定记录), 兜底使用 mode_key
                params = {"mode": mode_key, "sub_mode": None, "config": None}
            backup_params[mode_key] = dict(params)

        # 2. cleanup + 删除
        for mode_key, agent in list(agents.items()):
            if hasattr(agent, "cleanup"):
                try:
                    await agent.cleanup()
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[AgentManager] recreate cleanup failed (mode=%s): %s",
                        mode_key,
                        exc,
                    )
        for agent in agents.values():
            self._agent_last_used.pop(id(agent), None)
        del self.agents[channel_key]
        self._agent_create_params.pop(channel_key, None)
        logger.info(
            "[AgentManager] recreate_agent: channel %s agents dropped (modes=%s)",
            channel_key,
            existing_modes,
        )

        if not immediate:
            logger.info(
                "[AgentManager] recreate_agent: channel %s will rebuild on next get_agent()",
                channel_key,
            )

        # 3. 立即按原参数重建
        for mode_key, params in backup_params.items():
            try:
                await self._create_agent(
                    channel_key,
                    mode=params.get("mode") or mode_key,
                    config=params.get("config"),
                    sub_mode=params.get("sub_mode"),
                    cache_key=params.get("cache_key") or mode_key,
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "[AgentManager] recreate_agent: rebuild failed (mode=%s): %s",
                    mode_key,
                    exc,
                )
        logger.info(
            "[AgentManager] recreate_agent: channel %s rebuilt (modes=%s)",
            channel_key,
            existing_modes,
        )

    async def _process_disk_only_evolution(self, request: Any) -> Any:
        """Handle archives/rollback without create_instance / LLM client.

        Prefer a warm agent if one already exists; otherwise use an ephemeral
        JiuWenSwarm that only needs DeepAdapter + EvolutionStore.
        """
        from jiuwenswarm.server.runtime.agent_adapter.evolution_version import (
            disk_only_evolution_skill_dirs,
        )
        from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
        from jiuwenswarm.server.runtime.agent_adapter.session_skill_dirs import (
            bind_session_registered_skill_dirs,
            reset_session_registered_skill_dirs,
        )

        channel_id = getattr(request, "channel_id", "") or "default"
        params = getattr(request, "params", {}) if isinstance(getattr(request, "params", {}), dict) else {}
        mode_full = params.get("mode", "agent")
        mode = str(mode_full).split(".")[0] if mode_full else "agent"
        project_dir = params.get("project_dir")

        bound_skill_dirs = disk_only_evolution_skill_dirs(params)
        skill_dirs_token = None
        overlay_token = None
        ephemeral_agent: Any = None
        try:
            if bound_skill_dirs:
                skill_dirs_token = bind_session_registered_skill_dirs(bound_skill_dirs)

            existing = self.get_agent_nowait(
                channel_id,
                mode,
                project_dir=project_dir,
            )
            if existing is not None:
                return await existing.process_message(request)

            agent = JiuWenSwarm(
                user_workspace_dir=str(self._user_workspace_dir)
                if self._user_workspace_dir
                else None,
                agent_id=self.agent_id,
                service_id=self.service_id,
                skill_manager=await self._get_or_create_skill_manager(),
            )
            ephemeral_agent = agent
            setattr(agent, "_env_agent_id", self._env_agent_id)
            setattr(agent, "_env_service_id", self._env_service_id)
            setattr(agent, "_workspace_key", self._workspace_key)
            if self._latest_env_overrides:
                overlay = build_effective_env_overlay(self._latest_env_overrides)
                if overlay:
                    overlay_token = bind_task_env_overlay(overlay)
            logger.info(
                "[AgentManager] disk-only evolution RPC via ephemeral agent "
                "(skip create_instance): method=%s channel=%s",
                getattr(getattr(request, "req_method", None), "value", getattr(request, "req_method", None)),
                channel_id,
            )
            return await agent.process_message(request)
        finally:
            if overlay_token is not None:
                reset_task_env_overlay(overlay_token)
            if skill_dirs_token is not None:
                reset_session_registered_skill_dirs(skill_dirs_token)
            # 临时 facade 不进缓存，必须显式 cleanup：否则它的 SessionManager
            # 会带着 pending processor 被 GC（"Task was destroyed"）。
            if ephemeral_agent is not None:
                cleanup = getattr(ephemeral_agent, "cleanup", None)
                if callable(cleanup):
                    try:
                        result = cleanup()
                        if inspect.isawaitable(result):
                            await result
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "[AgentManager] disk-only evolution agent cleanup failed",
                            exc_info=True,
                        )

    def _resolve_request_mode(self, request: Any, params: dict) -> str:
        """解析请求的 agent 模式.

        优先取 params["mode"]；interrupt resume 请求（权限审批/确认/ask_user）
        以及 OfficeClaw 续聊未携带 mode 时，从 session metadata 读取原始请求的 mode，避免从
        code.normal 降级为 agent，导致 adapter 实例不匹配、无法恢复原
        interaction；其余情况默认 "agent"。

        Args:
            request: AgentRequest 对象
            params: request.params 字典

        Returns:
            完整 mode 字符串（如 "code.normal"、"agent.plan"）
        """
        from jiuwenswarm.server.handlers._shared import _uses_explicit_officeclaw_mode

        mode_full = params.get("mode")
        explicit_officeclaw = _uses_explicit_officeclaw_mode(request)
        is_interrupt_continuation = _is_interrupt_resume_request(request)
        keep_interrupted_mode = explicit_officeclaw and is_interrupt_continuation
        if mode_full and not keep_interrupted_mode:
            return str(mode_full)

        source = str(params.get("source") or "").strip()
        if is_interrupt_continuation or explicit_officeclaw:
            sid = getattr(request, "session_id", "") or ""
            if sid:
                try:
                    from jiuwenswarm.common.utils import resolve_tenant_sessions_dir
                    from jiuwenswarm.server.runtime.session.session_metadata import (
                        get_session_metadata,
                    )
                    sessions_root = resolve_tenant_sessions_dir(
                        self._workspace_key,
                        service_id=self._env_service_id,
                        agent_id=self._env_agent_id,
                    )
                    meta = get_session_metadata(
                        sid, cache_bust=True, enable_writeback=False,
                        sessions_root=sessions_root,
                    )
                    stored_mode = str(meta.get("mode") or "").strip()
                    stored_adapter = str(meta.get("adapter_mode") or "").strip().lower()
                    stored_work_mode = str(meta.get("work_mode") or "work").strip().lower()
                    normal_flash_session = (
                        stored_mode in {"agent", "agent.work.normal"}
                        and stored_adapter == "flash"
                    )
                    if explicit_officeclaw and normal_flash_session:
                        # 旧会话业务 mode 仍为 agent；审批恢复须保留已经选定的 Flash。
                        if stored_work_mode == "work":
                            stored_mode = "flash"
                    if stored_mode and stored_mode != "unknown":
                        # 回写 params，让下游 run_stream 等也能拿到正确 mode
                        params["mode"] = stored_mode
                        logger.info(
                            "[AgentManager] session continuation mode resolved"
                            " from session metadata: session_id=%s"
                            " mode=%s source=%s",
                            sid, stored_mode, source,
                        )
                        return stored_mode
                except Exception:
                    logger.debug(
                        "[AgentManager] resolve mode from session metadata failed",
                        exc_info=True,
                    )
        return str(mode_full) if mode_full else "agent"

    def _agent_lookup_from_request(self, request: Any) -> tuple[str, str | None, str | None]:
        """Resolve get_agent keys from a chat request.

        Must match ``AgentWebSocketServer._prepare_code_mode_chat_turn`` so the
        tenant-pool path reuses the same cached instance after plan-mode sync.
        """
        from jiuwenswarm.server.handlers._shared import resolve_request_runtime_mode

        params = getattr(request, "params", {}) if isinstance(getattr(request, "params", {}), dict) else {}
        # This helper restores the durable mode for interrupt continuations.
        # It may write ``params["mode"]`` from session metadata before the
        # runtime resolver below picks the matching manager/facade.
        self._resolve_request_mode(request, params)
        resolved = resolve_request_runtime_mode(request)
        mode, sub_mode = resolved.manager_mode, resolved.sub_mode
        agent_mode = "agent" if mode == "auto_harness" else mode
        adapter_mode = resolved.adapter_mode
        adapter_source = resolved.adapter_source
        # Handler preparation may have restored a durable Flash binding, or
        # selected the implementation before a config reload. Reuse that
        # decision for normal single-agent work, including its cache key.
        # Code, Team and Plan continue to use their own routing rules.
        if mode in {"agent", "flash"} and sub_mode is None:
            prepared_mode = getattr(request, "resolved_adapter_mode", None)
            if prepared_mode in {"agent", "flash"}:
                agent_mode = prepared_mode
                adapter_mode = prepared_mode
                adapter_source = getattr(request, "resolved_adapter_source", None)
        request.resolved_adapter_mode = adapter_mode
        request.resolved_adapter_source = adapter_source
        # The internal workspace and cwd are execution paths, not a selected
        # user project. Keep projectless Agent/Code cache identity projectless.
        project_dir = params.get("project_dir")
        if mode not in {"agent", "code", "auto_harness", "plan", "fast"} or agent_mode == "flash":
            project_dir = project_dir or params.get("workspace_dir") or params.get("cwd")
        if isinstance(project_dir, str):
            project_dir = project_dir.strip() or None
        else:
            project_dir = None
        source = str(params.get("source") or "").strip()
        is_interrupt_continuation = (
            source
            in {"permission_interrupt", "confirm_interrupt", "ask_user_interrupt"}
            and isinstance(params.get("answers"), list)
            and bool(str(params.get("request_id") or "").strip())
        )
        if project_dir is None and is_interrupt_continuation:
            sid = str(getattr(request, "session_id", "") or "").strip()
            if sid:
                try:
                    from jiuwenswarm.common.utils import resolve_tenant_sessions_dir
                    from jiuwenswarm.server.runtime.session.session_metadata import (
                        get_session_metadata,
                    )

                    sessions_root = resolve_tenant_sessions_dir(
                        self._workspace_key,
                        service_id=self._env_service_id,
                        agent_id=self._env_agent_id,
                    )
                    meta = get_session_metadata(
                        sid,
                        cache_bust=True,
                        enable_writeback=False,
                        sessions_root=sessions_root,
                    )
                    stored_project_dir = (
                        meta.get("project_dir") if isinstance(meta, dict) else None
                    )
                    if isinstance(stored_project_dir, str) and stored_project_dir.strip():
                        project_dir = stored_project_dir.strip()
                        params["project_dir"] = project_dir
                except Exception:
                    logger.debug(
                        "[AgentManager] resolve project_dir from session metadata failed",
                        exc_info=True,
                    )
        return agent_mode, sub_mode, project_dir

    async def process_message(self, request: Any) -> Any:
        """处理非流式请求.

        Args:
            request: AgentRequest 对象

        Returns:
            AgentResponse 对象
        """
        try:
            await self.wait_for_session_prewarm(getattr(request, "session_id", None))
            req_method = getattr(request, "req_method", None)
            req_method_value = getattr(req_method, "value", req_method)
            if isinstance(req_method_value, str) and req_method_value in _DISK_ONLY_EVOLUTION_METHODS:
                return await self._process_disk_only_evolution(request)

            agent = await self._get_agent_for_request(request)
            if agent is None:
                channel_id = _cron_agent_channel_for_request(request)
                raise RuntimeError(f"[AgentManager] No agent available for channel {channel_id}")

            return await agent.process_message(request)
        except Exception as e:
            logger.error(f"[AgentManager] Error in process_message: {e}", exc_info=True)
            raise

    async def process_message_stream(self, request: Any):
        """处理流式请求.

        Args:
            request: AgentRequest 对象

        Yields:
            AgentResponseChunk 对象
        """
        try:
            await self.wait_for_session_prewarm(getattr(request, "session_id", None))
            agent = await self._get_agent_for_request(request)
            if agent is None:
                channel_id = _cron_agent_channel_for_request(request)
                raise RuntimeError(f"[AgentManager] No agent available for channel {channel_id}")

            # 流式处理
            async for chunk in agent.process_message_stream(request):
                yield chunk
        except Exception as e:
            logger.error(f"[AgentManager] Error in process_message_stream: {e}", exc_info=True)
            raise

    async def cleanup(self) -> None:
        """清理所有 agent 实例."""
        await self.warm_pool.close()
        # 先取消并**等待**清扫任务退出(CR-10670-01):cancel() 不是同步抢占,
        # 若清扫正挂在 agent.cleanup() 上,不等待就继续清理 self.agents 会与
        # 清扫并发二次 cleanup 同一实例;句柄置 None 防止后续误判重启。
        sweep_task = self._idle_root_sweep_task
        self._idle_root_sweep_task = None
        if sweep_task is not None and not sweep_task.done():
            sweep_task.cancel()
            try:
                await sweep_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning(
                    "[AgentManager] idle root sweep task teardown failed",
                    exc_info=True,
                )
        retirement_tasks = [
            task
            for task in self._retirement_tasks.values()
            if task is not asyncio.current_task() and not task.done()
        ]
        if retirement_tasks:
            await asyncio.gather(*retirement_tasks, return_exceptions=True)
        for key, agents in list(self.agents.items()):
            for agent in agents.values():
                if hasattr(agent, "cleanup"):
                    try:
                        await agent.cleanup()
                    except Exception as e:
                        logger.warning("[AgentManager] Agent cleanup failed: %s", e)
            del self.agents[key]
        self._agent_create_params.clear()
        self._client_capabilities_by_channel.clear()
        self._session_create_tokens.clear()
        self._agent_borrowers.clear()
        self._agent_pins.clear()
        self._pending_idle_retirements.clear()
        self._retirement_tasks.clear()
        self._agent_create_locks.clear()
        logger.info("[AgentManager] All agents cleaned up")

    async def broadcast_rsi_harness_change(
        self,
        *,
        old_installation: dict[str, Any] | None,
        new_installation: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Hot-load an RSI Harness on agent/code facades only.

        This path intentionally calls the dedicated facade API, which owns
        ``DeepAgent.load_plugin`` LoadRecords and session fan-out.  It never
        touches the legacy ``harness-packages.json`` broadcast.
        """

        # ``new_installation=None`` is used only by the installer while
        # restoring the pre-install state after an active-pointer write
        # failure.  In that case the ``old_installation`` argument is the
        # version currently loaded in live agents and must be deactivated.
        operation = "activate"
        target_installation = new_installation
        if target_installation is None:
            if old_installation is None:
                return {"attempted": 0, "succeeded": 0, "failed": []}
            operation = "deactivate"
            target_installation = old_installation
        installation_id = str(target_installation.get("installation_id") or "").strip()
        runtime_path = str(target_installation.get("runtime_path") or "").strip()
        if not installation_id or not runtime_path:
            raise ValueError("RSI Harness installation record is incomplete")
        from jiuwenswarm.agents.harness.common.rsi.errors import RsiHarnessInstallConflict
        target_modes = {"agent", "code"}
        attempted = 0
        succeeded = 0
        failed: list[dict[str, str]] = []
        applied: list[Any] = []

        for channel_key, channel_agents in list(self.agents.items()):
            if not isinstance(channel_agents, dict):
                continue
            for cache_key, agent in list(channel_agents.items()):
                mode = str(cache_key).split(":", 1)[0]
                if mode not in target_modes:
                    continue
                attempted += 1
                try:
                    ensure = getattr(agent, "ensure_instance", None)
                    if callable(ensure):
                        await ensure()
                    apply = getattr(agent, "apply_rsi_harness_install", None)
                    if not callable(apply):
                        raise RuntimeError("agent facade does not support RSI Harness installation")
                    await apply(
                        operation,
                        config_path=runtime_path,
                        installation_id=installation_id,
                    )
                    succeeded += 1
                    applied.append(agent)
                except Exception as exc:  # noqa: BLE001 - rollback below
                    failed.append(
                        {
                            "channel": str(channel_key),
                            "agent": str(cache_key),
                            "error": str(exc),
                        }
                    )
                    break
            if failed:
                break

        if failed:
            rollback_failures: list[str] = []
            for agent in reversed(applied):
                try:
                    apply = getattr(agent, "apply_rsi_harness_install", None)
                    if not callable(apply):
                        continue
                    if old_installation:
                        await apply(
                            "activate",
                            config_path=str(old_installation.get("runtime_path") or ""),
                            installation_id=str(old_installation.get("installation_id") or ""),
                        )
                    else:
                        await apply(
                            "deactivate",
                            config_path=runtime_path,
                            installation_id=installation_id,
                        )
                except Exception as exc:  # noqa: BLE001 - expose rollback conflict
                    rollback_failures.append(str(exc))
            if rollback_failures:
                raise RsiHarnessInstallConflict(
                    "RSI Harness 广播失败且回滚失败: " + "; ".join(rollback_failures)
                )
            raise RsiHarnessInstallConflict(
                "RSI Harness 广播失败: " + "; ".join(item["error"] for item in failed)
            )
        return {"attempted": attempted, "succeeded": succeeded, "failed": failed}


