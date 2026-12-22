# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team lifecycle manager."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import re
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from openjiuwen.agent_teams.agent.team_agent import TeamAgent
from openjiuwen.agent_teams.runtime.background_task_controller import (
    BackgroundTaskController,
)
from openjiuwen.agent_teams.runtime.pool import RuntimeState
from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams import observability as team_observability
from openjiuwen.core.runner import Runner
from openjiuwen.core.common.logging import server_logger
from openjiuwen.harness import DeepAgent
from openjiuwen.harness.rails import (
    SkillEvolutionRail,
    TeamSkillCreateRail,
    TeamSkillEvolutionRail,
)
from jiuwenswarm.agents.harness.team.bootstrap import configure_agent_teams_home
from jiuwenswarm.agents.harness.team.swarmflow_btc import (
    pause_background_tasks,
    stop_background_tasks,
)
from jiuwenswarm.agents.harness.team.team_session_scope import TeamBootstrapParams
from jiuwenswarm.agents.harness.team.team_memory_scope import apply_shared_team_memory_dir
from jiuwenswarm.common.local_env_config import EnvNsKey, resolve_env_ns
from jiuwenswarm.common.log_preview import preview_text
from jiuwenswarm.common.utils import get_user_workspace_dir

configure_agent_teams_home()

from jiuwenswarm.agents.harness.team.config_loader import (
    load_team_spec_dict,
    merge_tip_default_headers,
)
from jiuwenswarm.common.stream_timeout_defaults import apply_stream_timeout_defaults
from jiuwenswarm.agents.harness.team.distributed_runtime import (
    ensure_postgresql_for_leader,
    extract_pg_endpoint,
    fallback_distributed_to_local,
    is_distributed_mode,
    missing_distributed_dependencies,
    is_pg_available,
    is_postgresql_storage,
    normalize_distributed_transport_fields,
    parse_port,
    run_command,
    runtime_member_name,
    runtime_role,
    try_start_pg_cluster,
)
from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import TeamMonitorHandler
from jiuwenswarm.agents.harness.team import kv_cache_hooks
from jiuwenswarm.agents.harness.team.remote_member_bootstrap import release_a2x_reservations_for_session
from jiuwenswarm.common.config import (
    get_config,
    get_default_models,
    get_evolution_review_trigger_enabled,
    get_skill_create_enabled,
    get_skill_evolution_enabled,
    get_team_evolution_signal_trigger_enabled,
)
from jiuwenswarm.agents.harness.observability_runtime import (
    bind_agentarts_tracer_provider,
    build_observability_config,
    ensure_span_registry_processor,
)
from jiuwenswarm.observability.config import load_trajectory_store_settings  # noqa: E402
from jiuwenswarm.observability.runtime import sync_trajectory_runtime  # noqa: E402
from jiuwenswarm.common.reasoning_injector import build_reasoning_model_request_kwargs
from jiuwenswarm.agents.harness.team.team_runtime_inheritance import (
    MemberInfo,
    RuntimeInfo,
    TeamWorkspaceInfo,
    build_member_rails,
)
from jiuwenswarm.server.runtime.session.session_metadata import (
    get_session_metadata,
    get_session_team_template_snapshot,
    resolve_session_runtime_team_name,
)

logger = logging.getLogger(__name__)

# Wall-clock cap for a single external command (pg_isready, systemctl, etc.).
_SUBPROCESS_TIMEOUT_SEC = 120.0
# After pg_ctlcluster/systemd reports start, the server may still be initializing.
_PG_POST_START_READY_MAX_SEC = 30.0
_PG_POST_START_READY_INIT_SLEEP = 0.4
_PG_POST_START_READY_MAX_SLEEP = 2.0
_PG_POST_START_READY_BACKOFF = 1.45
_PG_POST_START_LOG_EVERY_SEC = 5.0
_TEAM_STREAM_EXIT_GRACE_TIMEOUT_SEC = 1.5


def _safe_payload_preview(payload: Any) -> str:
    """Render an interact payload as a bounded single-line log fragment.

    Args:
        payload: Raw interact payload, either plain text or a team message
            object (``GodViewMessage`` / ``HumanAgentMessage`` / ...).

    Returns:
        Clipped text of the payload body, prefixed with the payload type when
        it is not a plain string.
    """
    if isinstance(payload, str):
        return preview_text(payload)
    body = getattr(payload, "body", None)
    text = body if isinstance(body, str) else str(payload)
    return f"<{type(payload).__name__}>{preview_text(text)}"

# ── Team Observability ──────────────────────────────────────
# Tracks whether observability is currently active so we can
# detect config toggles (enabled → disabled or vice-versa)
# and init / shutdown accordingly on each team request.
_observability_active: bool = False
_runtime_managed_observability: bool = False


def _get_unified_runtime() -> Any:
    from jiuwenswarm.telemetry import get_telemetry_runtime

    return get_telemetry_runtime()


def sync_team_observability() -> None:
    """Synchronize observability state with current config.

    Called before each ``Runner.run_agent_team_streaming`` so that
    hot-reloading the ``team_observability.enabled`` flag takes
    effect immediately:

    * disabled → enabled : ``init_observability()``
    * enabled → disabled : ``shutdown_observability()``
    * unchanged          : no-op

    Evolution also requests the provider when the explicit switch is disabled.
    """
    global _observability_active, _runtime_managed_observability

    config = get_config()
    trajectory_settings = load_trajectory_store_settings(config)
    try:
        unified_active = bool(_get_unified_runtime().is_unified_active())
    except Exception as exc:
        logger.debug("[TeamObservability] unified runtime lookup failed: %s", exc)
        unified_active = False
    if unified_active:
        _observability_active = True
        _runtime_managed_observability = True
        # Same gap as single-agent: unified runtime must still host the
        # shared TrajectorySpanProcessor for skill / team evolution rails.
        try:
            from openjiuwen.extensions.observability.demand import (
                ensure_trajectory_span_processor_attached,
            )

            ensure_trajectory_span_processor_attached()
        except Exception as exc:
            logger.warning(
                "[TeamObservability] failed to attach trajectory processor "
                "on unified path: %s",
                exc,
            )
        try:
            sync_trajectory_runtime(trajectory_settings, demand="team")
        except Exception as exc:
            logger.warning("[TeamObservability] trajectory runtime init failed: %s", exc)
        return
    if _runtime_managed_observability:
        _observability_active = False
        _runtime_managed_observability = False

    cfg = config.get("team_observability", {}) or {}
    evolution_requested = get_skill_evolution_enabled(config)
    want_enabled = bool(cfg.get("enabled", False)) or trajectory_settings.enabled or evolution_requested

    if not want_enabled:
        try:
            sync_trajectory_runtime(trajectory_settings, demand="team")
        except Exception as exc:
            logger.warning("[TeamObservability] trajectory runtime stop failed: %s", exc)
        if _observability_active:
            shutdown_team_observability()
        return

    try:
        traces_dir = str(cfg.get("traces_dir") or get_user_workspace_dir() / ".trace")
        obs_cfg = build_observability_config(
            cfg,
            service_name="jiuwenswarm",
            traces_dir=traces_dir,
        )
        agentarts_bound = bind_agentarts_tracer_provider(obs_cfg)
        provider_existed = team_observability.acquire_observability(obs_cfg)
        # 与单代理同一缺口：记忆插件子 Span 的三个请求字段靠这个处理器补齐。
        ensure_span_registry_processor(obs_cfg)
        if agentarts_bound and cfg.get("exporter", "otlp_grpc") == "file":
            # Preserve local traces while the wheel owns the shared APM exporter.
            from jiuwenswarm.agents.harness.agent_observability import (
                _attach_file_exporter_fanout,
            )

            _attach_file_exporter_fanout(traces_dir, cfg, runtime="team")
        was_active = _observability_active
        _observability_active = True
        try:
            sync_trajectory_runtime(trajectory_settings, demand="team")
        except Exception as exc:
            logger.warning("[TeamObservability] trajectory runtime init failed: %s", exc)
        if not was_active and not provider_existed:
            if cfg.get("exporter", "otlp_grpc") == "file":
                logger.info(
                    "[TeamObservability] enabled: exporter=%s traces_dir=%s",
                    cfg.get("exporter", "otlp_grpc"),
                    traces_dir,
                )
            else:
                logger.info(
                    "[TeamObservability] enabled: exporter=%s endpoint=%s",
                    cfg.get("exporter", "otlp_grpc"),
                    cfg.get("endpoint", "http://localhost:4317"),
                )
    except Exception as exc:
        _observability_active = False
        if evolution_requested:
            raise RuntimeError(
                "Team evolution observability initialization failed"
            ) from exc
        logger.warning("[TeamObservability] init failed: %s", exc)


def shutdown_team_observability() -> None:
    """Shutdown team observability (called on disable or process exit)."""
    global _observability_active, _runtime_managed_observability
    from jiuwenswarm.agents.harness.agent_observability import (
        _release_file_exporter_fanout,
    )

    _release_file_exporter_fanout("team")
    if not _observability_active:
        return
    if _runtime_managed_observability:
        _observability_active = False
        _runtime_managed_observability = False
        return
    try:
        team_observability.release_observability()
        _observability_active = False
        logger.info("[TeamObservability] disabled")
    except Exception as exc:
        logger.warning("[TeamObservability] shutdown failed: %s", exc)


@dataclass
class _TeamEvolutionSession:
    owner: EnvNsKey
    # A pooled harness may build a replacement rail from its original spec after a reload.
    leader_triggers: tuple[bool, bool] | None = None


@dataclass
class TeamRailMountContext:
    """Context needed to rebuild team rails after a hot config toggle."""

    agent: Any
    member_info: MemberInfo
    runtime: RuntimeInfo
    team_workspace: TeamWorkspaceInfo


async def _stop_team_messager(team_agent: Any, *, session_id: str) -> None:
    """Stop a team's mailbox transport so per-team ZMQ sockets release their ports."""
    infra = getattr(team_agent, "infra", None)
    messager = getattr(infra, "messager", None) if infra is not None else None
    stop = getattr(messager, "stop", None)
    if not callable(stop):
        return
    try:
        await stop()
        logger.info("[TeamManager] team messager stopped: session_id=%s", session_id)
    except Exception as exc:
        logger.warning("[TeamManager] team messager stop failed: session_id=%s error=%s", session_id, exc)


def _runner_team_runtime_manager(runner: Any) -> Any:
    """Return Runner's team runtime manager without calling its protected method."""
    attr_name = "_team_runtime_manager"
    manager = vars(runner).get(attr_name)
    if manager is None:
        from openjiuwen.agent_teams.runtime import TeamRuntimeManager

        manager = TeamRuntimeManager()
        setattr(runner, attr_name, manager)
    return manager


class TeamManager:
    """Manage team instances across sessions."""

    def __init__(self):
        # These TeamAgent objects are auxiliary runtimes used only by the
        # distributed teammate bootstrap path. Local leader execution is owned
        # by Runner's TeamRuntimePool instead.
        self._team_agents: dict[str, TeamAgent] = {}
        self._runner_team_agents: dict[str, TeamAgent] = {}
        self._team_monitors: dict[str, TeamMonitorHandler] = {}
        self._stream_tasks: dict[str, asyncio.Task] = {}
        # session_id → BackgroundTaskController（swarmflow 后台跑控票证表）。
        # 会话级而非回合级：暂停后恢复必须看到同一票证；仅在最终拆除时 pop。
        self._background_task_controllers: dict[str, BackgroundTaskController] = {}
        self._bootstrap_lock = asyncio.Lock()
        self._distributed_switch_lock = asyncio.Lock()
        self._session_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        # 当 cancel 请求到达时设置，通知正在执行的 pause 操作中止自身并让 cancel 执行
        self._cancel_requested: dict[str, bool] = {}
        # session_id → 在途 cancel 拆除的剩余调用数与完成信号（方案 A 闭环缺口 3）。
        # cancel_session_runtime 全程（含 settle/stop/finalize 慢 await）保持
        # "拆除在途"：清理可达数十秒，期间到达的 follow-up 请求必须能识别该
        # 状态并等待收尾（见 team_helpers 的 follow-up 归一化），不得 interact
        # 进垂死旧回合——否则随后完成的拆除会把旧回合连同 follow-up waiter
        # 一并带走（epoch 未递增 → 世代校验通过 → chat.error 误报"第一次
        # 继续失败"）。
        self._cancel_in_flight_counts: dict[str, int] = {}
        self._cancel_in_flight_events: dict[str, asyncio.Event] = {}
        # session_id → 最近一次 runtime 被中断拆除的原因（"cancelled" / "paused"）。
        # 供 follow-up waiter 区分"流任务因中断拆除而退出"与"正常 team.completed"：
        # _cancel_requested 在 cancel_session_runtime 内即被 pop，活不到 waiter 醒来
        # 的时刻，故由本表跨清理存活到 waiter 查询，并在下一轮 stream task 注册时清除。
        self._session_terminal_states: dict[str, str] = {}
        # session_id → 单调递增的 runtime 世代号。每个新回合注册 pending runtime
        # （prepare_runtime_activation）时递增一次；cancel/pause 在入口捕获当前世代，
        # 并在破坏性步骤前校验——世代变了说明慢 await（如 30 人团队 Runner 清理
        # ~53s）期间已有新回合注册，本次迟到拆除必须放弃，不得误杀新回合。
        self._session_runtime_epochs: dict[str, int] = {}
        # 追踪当前正在执行的 pause 任务，供 cancel 抢占取消
        self._active_pause_tasks: dict[str, asyncio.Task] = {}
        self._active_team_names: dict[str, str] = {}
        self._pending_team_names: dict[str, str] = {}
        # session_id → list of (request_id, asyncio.Queue) waiters
        self._pending_waiters: dict[str, list[tuple[str, asyncio.Queue]]] = {}
        # session_id → cron team round completion state. Lifetime-coupled to
        # _pending_waiters: set by _try_finish_cron_team_stream, popped by the
        # finisher coroutines once the cron stream ends.
        self._cron_team_completion: dict[str, dict[str, Any]] = {}
        # Sessions that have successfully initialized a team runtime at least once.
        # Persists across stream lifecycles so follow-up requests are not
        # misidentified as first requests.
        self._initialized_sessions: set[str] = set()
        # session_id → TeamSkillEvolutionRail instance (set by customizer, used for drain/approval)
        self._team_skill_rails: dict[str, Any] = {}
        self._team_evolution_sessions: dict[str, _TeamEvolutionSession] = {}
        # session_id → member SkillEvolutionRail instances
        self._team_member_skill_evolution_rails: dict[str, list[Any]] = {}
        # session_id → TeamSkillCreateRail instance
        self._team_skill_create_rails: dict[str, Any] = {}
        # session_id → context used to rebuild team rails on config enable
        self._team_rail_contexts: dict[str, TeamRailMountContext] = {}
        # session_id → live rails and owning DeepAgent, for hot-unregister
        self._team_live_rails: dict[str, list[tuple[Any, Any]]] = {}
        # session_id → evolution watcher task
        self._team_evolution_watchers: dict[str, asyncio.Task] = {}
        # session_id → runtime_ready requested a watcher before the rail registered
        self._pending_team_evolution_watcher_sessions: set[str] = set()
        # session_id -> team workspace skills directory used as the shared link view.
        # session_id → workflow handler instance
        self._workflow_handlers: dict[str, Any] = {}
        # session_id → True once a team-building event (team.member,
        # team.task, workflow.updated) has been broadcast in the current
        # round.  Reset when a new round starts.
        self._seen_team_events: dict[str, bool] = {}
        # session_id → True after workflow.updated(status=completed/…)
        # is received.  When True, chat.final is no longer suppressed
        # even if seen_team_events is True.
        self._workflow_completed: dict[str, bool] = {}
        # session_id → True once the is_complete frame for the current round
        # has been claimed.  Lets both the edge path and the poll path
        # (team.completed) dedup to exactly one processing_status(is_complete)
        # broadcast per round.  Reset at round start.
        self._round_complete_emitted: dict[str, bool] = {}

    def has_stream_task(self, session_id: str) -> bool:
        return session_id in self._stream_tasks

    def owns_stream_task(self, session_id: str, task: asyncio.Task | None) -> bool:
        """Only the registered stream may finalize this session's current round."""
        return self._stream_tasks.get(session_id) is task

    def pop_stream_task(self, session_id: str) -> asyncio.Task | None:
        return self._stream_tasks.pop(session_id, None)

    def record_session_terminal_state(self, session_id: str, state: str) -> None:
        """Record why the session's team runtime was last torn down (cancelled/paused)."""
        self._session_terminal_states[session_id] = state

    def get_session_terminal_state(self, session_id: str) -> str | None:
        """Return the last recorded interrupt teardown reason, if any.

        Read by the follow-up waiter when it exits because the team stream task
        disappeared, to report an interrupted terminal state instead of a false
        completion. Cleared when a new stream round registers.
        """
        return self._session_terminal_states.get(session_id)

    def clear_session_terminal_state(self, session_id: str) -> None:
        self._session_terminal_states.pop(session_id, None)

    def bump_session_runtime_epoch(self, session_id: str) -> int:
        """Advance and return the per-session runtime generation.

        Called once at the start of every new team round, when
        prepare_runtime_activation registers the pending runtime. Round-scoped
        teardown operations (cancel/pause) capture the epoch at entry and
        re-validate it before destructive steps: a changed epoch means a newer
        round started while the teardown was stuck in a slow await, so the late
        teardown must be abandoned instead of tearing down the new round.
        """
        epoch = self._session_runtime_epochs.get(session_id, 0) + 1
        self._session_runtime_epochs[session_id] = epoch
        return epoch

    def get_session_runtime_epoch(self, session_id: str) -> int:
        return self._session_runtime_epochs.get(session_id, 0)

    def _is_current_runtime_epoch(self, session_id: str, epoch: int) -> bool:
        """Return True when no new round has started since ``epoch`` was captured."""
        return self._session_runtime_epochs.get(session_id, 0) == epoch

    def has_pending_cancel(self, session_id: str) -> bool:
        """该 session 是否有 cancel 拆除尚未收尾（覆盖 settle/stop/finalize 全程）。"""
        return self._cancel_in_flight_counts.get(session_id, 0) > 0

    async def wait_for_cancel_settled(self, session_id: str, timeout_sec: float) -> bool:
        """等待在途 cancel 拆除收尾。

        Returns:
            True: 无在途拆除，或已在时限内收尾。
            False: 超时仍在途，或跟踪状态失配无法确认；不得继续投递或重建。
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout_sec)
        while self.has_pending_cancel(session_id):
            event = self._cancel_in_flight_events.get(session_id)
            if event is None:
                # 防御：计数与信号失配（_begin/_end 同步成对维护，正常不可达）。
                # 与超时分支同语义返回 False——无法确认收尾就不谎报已收尾，
                # 调用方必须停止本次续跑。
                logger.warning(
                    "[TeamManager] cancel in-flight tracking mismatch "
                    "(treated as unsettled): session_id=%s count=%s",
                    session_id,
                    self._cancel_in_flight_counts.get(session_id),
                )
                return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            try:
                await asyncio.wait_for(event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return False
        return True

    def _begin_cancel_in_flight(self, session_id: str) -> None:
        """标记该 session 的 cancel 拆除在途（并发 cancel 计数累加）。"""
        count = self._cancel_in_flight_counts.get(session_id, 0)
        self._cancel_in_flight_counts[session_id] = count + 1
        if count == 0:
            self._cancel_in_flight_events[session_id] = asyncio.Event()

    def _end_cancel_in_flight(self, session_id: str) -> None:
        """收尾在途 cancel：最后一个调用结束时置位完成信号、清理跟踪状态。"""
        count = self._cancel_in_flight_counts.get(session_id, 0)
        if count <= 1:
            self._cancel_in_flight_counts.pop(session_id, None)
            event = self._cancel_in_flight_events.pop(session_id, None)
            if event is not None:
                event.set()
        else:
            self._cancel_in_flight_counts[session_id] = count - 1

    def is_session_initialized(self, session_id: str) -> bool:
        """Return whether the session has ever initialized a team runtime."""
        return session_id in self._initialized_sessions

    def clear_session_initialized(self, session_id: str) -> None:
        """Clear the initialized marker for a session (e.g. on stream end)."""
        self._initialized_sessions.discard(session_id)

    def has_waiters(self, session_id: str) -> bool:
        """Return whether there are pending waiters for the given session."""
        return bool(self._pending_waiters.get(session_id))

    def add_waiter(self, session_id: str, request_id: str, queue: asyncio.Queue) -> None:
        """Register a waiter queue for a session's event stream."""
        self._pending_waiters.setdefault(session_id, []).append((request_id, queue))

    def remove_waiter(self, session_id: str, request_id: str) -> None:
        """Remove a waiter by request_id; clean up empty lists."""
        waiters = self._pending_waiters.get(session_id)
        if waiters is None:
            return
        remaining = [(rid, q) for rid, q in waiters if rid != request_id]
        if remaining:
            self._pending_waiters[session_id] = remaining
        else:
            self._pending_waiters.pop(session_id, None)

    def broadcast_event(self, session_id: str, event: dict[str, Any]) -> None:
        """Broadcast an event to all request queues waiting on the same session."""
        waiters = self._pending_waiters.get(session_id)
        if waiters:
            for request_id, queue in waiters:
                try:
                    queue.put_nowait(dict(event))
                except Exception:
                    logger.debug(
                        "[TeamManager] broadcast failed: session_id=%s request_id=%s",
                        session_id,
                        request_id,
                    )

    # --- seen_team_events tracking ---
    # A session enters "team" mode once any team-building event (team.member,
    # team.task, workflow.updated, team.runtime_ready) is broadcast.  While
    # the flag is set, chat.final must NOT be forwarded to the frontend
    # because the team may still be running; only team.completed (via
    # chat.processing_status is_complete=True) should finalize the round.

    def mark_seen_team_events(self, session_id: str) -> None:
        """Record that a team-building event has been broadcast for this session."""
        self._seen_team_events[session_id] = True

    def has_seen_team_events(self, session_id: str) -> bool:
        """Return whether any team-building event has been broadcast in this round."""
        return self._seen_team_events.get(session_id, False)

    def reset_seen_team_events(self, session_id: str) -> None:
        """Reset the flag at the start of a new conversation round."""
        self._seen_team_events.pop(session_id, None)

    def claim_round_complete(self, session_id: str) -> bool:
        """Check-and-set per-round completion.

        True if this call is the first to claim completion for the round
        (caller broadcasts the is_complete frame). False if already
        claimed (idempotent: skip the broadcast). Reset by
        ``reset_round_complete`` at round start.
        """
        if self._round_complete_emitted.get(session_id):
            return False
        self._round_complete_emitted[session_id] = True
        return True

    def reset_round_complete(self, session_id: str) -> None:
        self._round_complete_emitted.pop(session_id, None)

    def mark_workflow_completed(self, session_id: str) -> None:
        """Mark that the workflow has reached a terminal status."""
        self._workflow_completed[session_id] = True

    def is_workflow_completed(self, session_id: str) -> bool:
        return self._workflow_completed.get(session_id, False)

    def reset_workflow_completed(self, session_id: str) -> None:
        self._workflow_completed.pop(session_id, None)

    def get_waiters(self, session_id: str) -> list[tuple[str, asyncio.Queue]]:
        """Return the (request_id, queue) pairs waiting on the given session."""
        return self._pending_waiters.get(session_id, [])

    def get_cron_completion(self, session_id: str) -> dict[str, Any] | None:
        """Return the cron team round completion state for the session, if any."""
        return self._cron_team_completion.get(session_id)

    def setdefault_cron_completion(
        self, session_id: str, default: dict[str, Any]
    ) -> dict[str, Any]:
        """Get or create the cron team round completion state for the session."""
        return self._cron_team_completion.setdefault(session_id, default)

    def pop_cron_completion(self, session_id: str) -> dict[str, Any] | None:
        """Drop the cron team round completion state for the session."""
        return self._cron_team_completion.pop(session_id, None)

    def get_background_task_controller(self, session_id: str) -> BackgroundTaskController:
        """The session's pause/resume/stop surface for background work (swarmflow runs).

        Session-scoped, not round-scoped: a pause in one round and a resume in
        a later round must observe the same ticket registry, and the leader
        NativeHarness that hosts the runs is rebuilt every round. Lazily
        created; dropped by ``_cleanup_runtime_locals`` only when the team is
        torn down for good (a paused team keeps its tickets).
        """
        controller = self._background_task_controllers.get(session_id)
        if controller is None:
            controller = BackgroundTaskController()
            self._background_task_controllers[session_id] = controller
        return controller

    def find_background_task_controller(
        self, session_id: str
    ) -> BackgroundTaskController | None:
        """The session's controller when one already exists, else None.

        Read-only companion of :meth:`get_background_task_controller`: state
        checks must not lazily seed the registry with an empty controller.
        """
        return self._background_task_controllers.get(session_id)

    def has_swarmflow_runs(self, session_id: str) -> bool:
        """Whether the session's controller still holds active or paused runs.

        A swarmflow background run outlives the leader round: after the round
        ends the stream task and active markers are gone, yet the run keeps
        burning tokens. Lifecycle short-circuits keyed only on the foreground
        round would silently skip these runs, so this is the "background work
        exists" leg of those checks.
        """
        controller = self._background_task_controllers.get(session_id)
        if controller is None:
            return False
        return bool(getattr(controller, "_active", None)) or bool(
            getattr(controller, "_paused", None)
        )

    def is_runtime_active(self, session_id: str) -> bool:
        """Return whether a Runner-owned runtime is active for the session."""
        return session_id in self._active_team_names

    def is_runtime_pending(self, session_id: str) -> bool:
        """Return whether runtime activation is pending for the session."""
        return session_id in self._pending_team_names

    def get_active_team_name(self, session_id: str) -> str | None:
        """Return the active Runner-owned team name for the session."""
        return self._active_team_names.get(session_id)

    def get_runtime_team_snapshot(self) -> dict[str, dict[str, str]]:
        """Return session -> team runtime status for active/pending team runs."""
        snapshot: dict[str, dict[str, str]] = {}
        for sid, team_name in self._active_team_names.items():
            snapshot[sid] = {"team_name": team_name, "state": "active"}
        for sid, team_name in self._pending_team_names.items():
            snapshot.setdefault(sid, {"team_name": team_name, "state": "pending"})
        return snapshot

    def _get_lifecycle_lock(self, session_id: str) -> asyncio.Lock:
        """Return the lock that serializes lifecycle operations for a session."""
        if self._is_distributed_mode(get_config()):
            return self._bootstrap_lock

        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock

    def get_monitor(self, session_id: str) -> TeamMonitorHandler | None:
        return self._team_monitors.get(session_id)

    def pop_monitor(self, session_id: str) -> TeamMonitorHandler | None:
        """Remove and return a stale monitor before rebinding it."""
        return self._team_monitors.pop(session_id, None)

    def get_team_evolution_watcher(self, session_id: str) -> asyncio.Task | None:
        return self._team_evolution_watchers.get(session_id)

    def register_team_evolution_watcher(self, session_id: str, task: asyncio.Task) -> None:
        self._team_evolution_watchers[session_id] = task

    def pop_team_evolution_watcher(self, session_id: str) -> asyncio.Task | None:
        return self._team_evolution_watchers.pop(session_id, None)

    def mark_team_evolution_watcher_deferred(self, session_id: str) -> None:
        self._pending_team_evolution_watcher_sessions.add(session_id)

    def consume_team_evolution_watcher_deferred(self, session_id: str) -> bool:
        if session_id not in self._pending_team_evolution_watcher_sessions:
            return False
        self._pending_team_evolution_watcher_sessions.discard(session_id)
        return True

    @staticmethod
    def _is_distributed_mode(config_base: dict[str, Any]) -> bool:
        return is_distributed_mode(config_base)

    @staticmethod
    def _runtime_role(config_base: dict[str, Any]) -> str:
        return runtime_role(config_base)

    @staticmethod
    def _runtime_member_name(config_base: dict[str, Any], team_cfg: dict[str, Any]) -> str | None:
        return runtime_member_name(config_base, team_cfg)

    @staticmethod
    def _normalize_distributed_transport_fields(
        config_base: dict[str, Any],
        team_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        return normalize_distributed_transport_fields(config_base, team_cfg)

    @staticmethod
    def normalize_distributed_transport_fields(
        config_base: dict[str, Any],
        team_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """Public wrapper for distributed transport normalization."""
        return TeamManager._normalize_distributed_transport_fields(config_base, team_cfg)

    @staticmethod
    def _parse_port(value: Any, default: int, field_name: str) -> int:
        return parse_port(value, default, field_name)

    @staticmethod
    def parse_port(value: Any, default: int, field_name: str) -> int:
        """Public wrapper for validated port parsing."""
        return TeamManager._parse_port(value, default, field_name)

    @staticmethod
    def _normalize_team_identity_fields(team_cfg: dict[str, Any]) -> dict[str, Any]:
        normalized_cfg = copy.deepcopy(team_cfg)
        leader_cfg = normalized_cfg.get("leader", {})
        if isinstance(leader_cfg, dict):
            display_name = str(leader_cfg.get("display_name", "")).strip()
            name = str(leader_cfg.get("name", "")).strip()
            if display_name and not name:
                leader_cfg["name"] = display_name
            elif name and not display_name:
                leader_cfg["display_name"] = name

        members = normalized_cfg.get("predefined_members", [])
        if isinstance(members, list):
            for member in members:
                if not isinstance(member, dict):
                    continue
                display_name = str(member.get("display_name", "")).strip()
                name = str(member.get("name", "")).strip()
                if display_name and not name:
                    member["name"] = display_name
                elif name and not display_name:
                    member["display_name"] = name
        return normalized_cfg

    @staticmethod
    def build_session_scoped_team_name(team_name: str, session_id: str) -> str:
        """构造 session 作用域的 team_name（对外公开 API）。

        供网关等外部模块做 team/session 一致性校验时复用，避免直接访问受保护成员。
        """
        base_name = str(team_name or "").strip() or "team"
        raw_session_id = str(session_id or "").strip()
        session_suffix = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_session_id)
        session_suffix = session_suffix.strip("._-")
        if raw_session_id and session_suffix != raw_session_id:
            digest = hashlib.sha256(raw_session_id.encode("utf-8")).hexdigest()[:12]
            session_suffix = f"{session_suffix}_{digest}" if session_suffix else digest
        if not session_suffix:
            return base_name
        if base_name.endswith(f"_{session_suffix}"):
            return base_name
        return f"{base_name}_{session_suffix}"

    @staticmethod
    def _apply_session_scoped_team_name(
        spec: TeamAgentSpec,
        *,
        session_id: str,
    ) -> None:
        spec.team_name = TeamManager.build_session_scoped_team_name(
            spec.team_name,
            session_id,
        )

    @staticmethod
    def _load_team_spec(
        session_id: str,
        *,
        requested_model_name: str | None = None,
        requested_model_ref: str | None = None,
        template_id: str | None = None,
        template_snapshot: dict[str, Any] | None = None,
        strict_template: bool = False,
        config_base: dict[str, Any] | None = None,
    ) -> TeamAgentSpec:
        runtime_config = config_base if config_base is not None else get_config()
        # Keep dependency checks scoped to distributed mode to make the
        # control flow explicit at the call site (local mode bypasses checks).
        if TeamManager._is_distributed_mode(runtime_config):
            missing = missing_distributed_dependencies(runtime_config)
            if missing:
                missing_list = ", ".join(missing)
                logger.warning(
                    "[TeamManager][MISSING_DISTRIBUTE_DEPS] missing=%s",
                    missing_list,
                )
                logger.error(
                    "[TeamManager][FALLBACK_TO_LOCAL] "
                    "distributed runtime is not available; downgraded to local mode "
                    "for current process"
                )
                logger.warning(
                    "[TeamManager][ACTION] install via: "
                    "pip install -e \".[distribute]\" or uv sync --extra distribute"
                )
                runtime_config = fallback_distributed_to_local(runtime_config)

        spec_dict = load_team_spec_dict(
            config_base=runtime_config,
            requested_model_name=requested_model_name,
            requested_model_ref=requested_model_ref,
            template_id=template_id,
            template_snapshot=template_snapshot,
            strict_template=strict_template,
        )
        spec_dict = TeamManager._normalize_team_identity_fields(spec_dict)
        if TeamManager._is_distributed_mode(runtime_config):
            spec_dict = TeamManager._normalize_distributed_transport_fields(runtime_config, spec_dict)

        # When models.defaults has more than one entry, populate model_pool
        # and set model_pool_strategy to by_model_name so team members
        # can be assigned different model endpoints from the pool.
        default_models = [] if requested_model_ref else get_default_models(runtime_config)
        if len(default_models) > 1:
            from openjiuwen.agent_teams.schema.team import ModelPoolEntry

            pool_entries: list[dict] = []
            for entry in default_models:
                mcc = apply_stream_timeout_defaults(
                    merge_tip_default_headers(entry.get("model_client_config") or {})
                )
                mco = entry.get("model_config_obj") or {}
                if not mcc.get("model_name"):
                    continue
                # Map the internal ``reasoning_level`` hint to provider-specific
                # params here; leaving it raw would let ``ModelRequestConfig``
                # (extra=allow) forward it to ``AsyncCompletions.create()`` and
                # raise ``unexpected keyword argument 'reasoning_level'``.
                request_config = build_reasoning_model_request_kwargs(
                    model_client_config=mcc,
                    model_config_obj=mco,
                    model_name=mcc["model_name"],
                )
                request_config.pop("model", None)
                pool_entry = ModelPoolEntry(
                    model_name=mcc["model_name"],
                    api_key=mcc.get("api_key", ""),
                    api_base_url=mcc.get("api_base", ""),
                    api_provider=mcc.get("client_provider", ""),
                    metadata={
                        "client": {
                            k: v for k, v in mcc.items()
                            if k not in ("model_name", "api_key", "api_base", "client_provider") and v is not None
                        },
                        "request": request_config,
                    },
                )
                pool_entries.append(pool_entry.model_dump())

            if pool_entries:
                spec_dict["model_pool"] = pool_entries
                spec_dict["model_pool_strategy"] = "by_model_name"

        return TeamAgentSpec.model_validate(spec_dict)

    @staticmethod
    def _find_session_binding(session_id: str):
        """Look up the global session→team binding, fail-open on store errors."""
        try:
            from jiuwenswarm.server.runtime.team_binding_store import (
                get_team_binding_store,
            )

            return get_team_binding_store().find_by_session(session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[TeamManager] team binding store lookup failed: "
                "session_id=%s: %s",
                session_id,
                exc,
            )
            return None

    @staticmethod
    def _metadata_matches_session_binding(
        team_name: str,
        template_id: str,
        runtime_team_name: str,
        binding,
        session_id: str,
    ) -> bool:
        entity = str(getattr(binding, "team_name", "") or "").strip()
        if not entity or not team_name:
            return False
        if team_name != entity:
            return False
        binding_template_id = str(getattr(binding, "template_id", "") or "").strip()
        if binding_template_id and template_id and template_id != binding_template_id:
            return False
        expected_runtime = TeamManager.build_session_scoped_team_name(
            entity,
            session_id,
        )
        if runtime_team_name and runtime_team_name not in {expected_runtime, entity}:
            return False
        return True

    @staticmethod
    def _persist_session_team_binding_fields(
        session_id: str,
        *,
        team_name: str,
        runtime_team_name: str,
        template_id: str,
        sessions_root: str | Path | None = None,
    ) -> None:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            update_session_metadata,
        )

        update_session_metadata(
            session_id=session_id,
            team_name=team_name,
            runtime_team_name=runtime_team_name,
            team_template_id=template_id,
            touch_last_message_at=False,
            sync=True,
            sessions_root=sessions_root,
        )

    @staticmethod
    def _reconcile_team_identity_from_binding(
        session_id: str,
        *,
        binding,
        team_name: str,
        runtime_team_name: str,
        template_id: str,
        sessions_root: str | Path | None = None,
    ) -> tuple[str, str, str] | None:
        """Apply binding-store authority when metadata is missing or polluted."""
        entity = str(getattr(binding, "team_name", "") or "").strip()
        binding_template_id = str(getattr(binding, "template_id", "") or "").strip()
        if not entity:
            return None
        if TeamManager._metadata_matches_session_binding(
            team_name,
            template_id,
            runtime_team_name,
            binding,
            session_id,
        ):
            return None
        expected_runtime = TeamManager.build_session_scoped_team_name(
            entity,
            session_id,
        )
        reconciled_template_id = binding_template_id or template_id
        try:
            TeamManager._persist_session_team_binding_fields(
                session_id,
                team_name=entity,
                runtime_team_name=expected_runtime,
                template_id=reconciled_template_id,
                sessions_root=sessions_root,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[TeamManager] team binding metadata heal failed (non-fatal): "
                "session_id=%s team_name=%s: %s",
                session_id,
                entity,
                exc,
            )
        logger.info(
            "[TeamManager] reconciled session team identity from binding store: "
            "session_id=%s team_name=%s template_id=%s",
            session_id,
            entity,
            reconciled_template_id,
        )
        return entity, expected_runtime, reconciled_template_id

    @staticmethod
    def _lookup_bound_team_identity(
        session_id: str,
        *,
        config_base: dict[str, Any] | None = None,
        sessions_root: str | Path | None = None,
    ) -> tuple[str | None, str | None, str | None, dict[str, Any] | None]:
        metadata_kwargs: dict[str, Any] = {"cache_bust": True}
        if sessions_root is not None:
            metadata_kwargs["sessions_root"] = sessions_root
        metadata = get_session_metadata(session_id, **metadata_kwargs)
        team_name = str(metadata.get("team_name") or "").strip()
        runtime_team_name = resolve_session_runtime_team_name(metadata)
        template_id = str(metadata.get("team_template_id") or "").strip()
        binding = TeamManager._find_session_binding(session_id)
        if binding is not None:
            reconciled = TeamManager._reconcile_team_identity_from_binding(
                session_id,
                binding=binding,
                team_name=team_name,
                runtime_team_name=runtime_team_name,
                template_id=template_id,
                sessions_root=sessions_root,
            )
            if reconciled is not None:
                team_name, runtime_team_name, template_id = reconciled
        template_snapshot = get_session_team_template_snapshot(
            session_id,
            sessions_root=sessions_root,
        )
        if template_snapshot is None and isinstance(metadata.get("team_template_snapshot"), dict):
            template_snapshot = copy.deepcopy(metadata["team_template_snapshot"])
        if team_name:
            from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store
            from jiuwenswarm.server.runtime.team_entity_store import ensure_team_entity, ensure_team_entity_for_binding

            runtime_config = config_base if config_base is not None else get_config()
            binding = get_team_binding_store().get(team_name)
            if template_snapshot is not None:
                entity = None
            elif binding is not None:
                if not template_id:
                    template_id = binding.template_id
                entity = ensure_team_entity_for_binding(binding, config_base=runtime_config)
            else:
                legacy_snapshot = (
                    copy.deepcopy(metadata.get("team_template_snapshot"))
                    if isinstance(metadata.get("team_template_snapshot"), dict)
                    else None
                )
                entity = ensure_team_entity(
                    team_name=team_name,
                    template_id=template_id,
                    template_snapshot=legacy_snapshot,
                    config_base=runtime_config,
                )
            if template_snapshot is None and entity is not None:
                template_id = entity.template_id
                template_snapshot = copy.deepcopy(entity.template_snapshot)
        # 模板漂移自愈：live 模板 vs 冻结快照指纹比对，漂移则刷新两处冻结副本。
        # fail-open：reconcile 任何异常都原样返回 frozen，不阻断 chat。
        # Session-generated (v2 Swarm / auto-bind) keeps frozen open-library
        # skills=[] — must not rehydrate whitelist from live preset.
        # runtime_config 已在上方解析（仅当 team_name 真值时定义）。
        if team_name and template_id and isinstance(template_snapshot, dict):
            from jiuwenswarm.server.runtime.team_snapshot_refresh import (
                reconcile_session_team_snapshot,
            )

            # Optional: session-web adds should_skip_live_template_reconcile.
            # Soft-import so visibility-only builds never ModuleNotFoundError.
            skip_reconcile = False
            try:
                from jiuwenswarm.server.runtime.swarm_skill_session import (
                    should_skip_live_template_reconcile,
                )
            except ImportError:
                should_skip_live_template_reconcile = None  # type: ignore[assignment]
            if callable(should_skip_live_template_reconcile):
                skip_reconcile = bool(should_skip_live_template_reconcile(metadata))

            if skip_reconcile:
                logger.debug(
                    "[TeamManager] skip live template reconcile for "
                    "session-generated team: session_id=%s team=%s",
                    session_id,
                    team_name,
                )
            else:
                template_snapshot = reconcile_session_team_snapshot(
                    session_id=session_id,
                    team_name=team_name,
                    template_id=template_id,
                    frozen_snapshot=template_snapshot,
                    config_base=runtime_config,
                    sessions_root=sessions_root,
                )
        return (
            team_name or None,
            runtime_team_name or None,
            template_id or None,
            template_snapshot,
        )

    @staticmethod
    def _recover_torn_team_binding(
        session_id: str,
        *,
        sessions_root: str | Path | None = None,
    ) -> tuple[str, str, str] | None:
        """Recover a team binding lost to torn session metadata storage.

        ``team.session.bind`` persists the session→team mapping in the global
        binding store (``bindings.json``), while per-session metadata may be
        written under a different tenant sessions root than the one the
        runtime reads. When metadata carries no team binding but the binding
        store does, trust the store (binding source of truth) and heal the
        metadata in place so subsequent turns converge back to it.

        Fail-open: any store/heal error returns ``None`` (or is swallowed) so
        the caller keeps its previous fallback behavior.

        Returns:
            ``(team_name, runtime_team_name, template_id)`` or ``None``.
        """
        binding = TeamManager._find_session_binding(session_id)
        if binding is None:
            return None
        return TeamManager._reconcile_team_identity_from_binding(
            session_id,
            binding=binding,
            team_name="",
            runtime_team_name="",
            template_id="",
            sessions_root=sessions_root,
        )

    def _load_session_team_spec(
        self,
        session_id: str,
        *,
        requested_model_name: str | None = None,
        requested_model_ref: str | None = None,
        config_base: dict[str, Any] | None = None,
        sessions_root: str | Path | None = None,
    ) -> tuple[TeamAgentSpec, bool]:
        lookup_kwargs: dict[str, Any] = {}
        if config_base is not None:
            lookup_kwargs["config_base"] = config_base
        if sessions_root is not None:
            lookup_kwargs["sessions_root"] = sessions_root
        (
            team_name,
            runtime_team_name,
            template_id,
            template_snapshot,
        ) = self._lookup_bound_team_identity(session_id, **lookup_kwargs)
        load_kwargs: dict[str, Any] = {}
        if requested_model_name is not None:
            load_kwargs["requested_model_name"] = requested_model_name
        if requested_model_ref is not None:
            load_kwargs["requested_model_ref"] = requested_model_ref
        if template_id is not None:
            load_kwargs["template_id"] = template_id
            load_kwargs["strict_template"] = template_snapshot is None
        if template_snapshot is not None:
            load_kwargs["template_snapshot"] = template_snapshot
        if config_base is not None:
            load_kwargs["config_base"] = config_base
        spec = self._load_team_spec(session_id, **load_kwargs)
        if team_name:
            # Keep the runtime identity session-scoped (task board / DB /
            # worktree isolation); only the shared memory directory is promoted
            # to the logical team.
            spec.team_name = runtime_team_name or team_name
            apply_shared_team_memory_dir(
                spec,
                session_id=session_id,
                logical_team_name=team_name,
                runtime_team_name=spec.team_name,
            )
            return spec, True
        return spec, False


    async def get_swarm_enriched_team_spec(
        self,
        session_id: str,
        *,
        mode: str,
        project_dir: str | None = None,
        request_id: str | None = None,
        channel_id: str | None = None,
        request_metadata: dict[str, Any] | None = None,
        requested_model_name: str | None = None,
        requested_model_ref: str | None = None,
        config_base: dict[str, Any] | None = None,
        sessions_root: str | Path | None = None,
        swarmflow_config: dict | None = None,
    ) -> TeamAgentSpec:
        """Build a team spec via provider-based assembly (no parent DeepAgent).

        Sources every member capability from the shared config source through
        ``enrich_team_spec_for_swarm`` instead of inheriting from a pre-built
        single agent, so creating a team never requires constructing one first.

        Args:
            session_id: Active session id.
            mode: Request mode (e.g. "team").
            project_dir: Resolved project directory, if any.
            request_id: Originating request id, if any.
            channel_id: Raw channel id from the request, if any.
            request_metadata: Request metadata mapping.
            swarmflow_config: Optional session-level swarmflow overlay
                (``enable_swarmflow`` / ``swarmflow_budget`` / ``swarmflow_worktree``).
                Defaults remain False when omitted — do not force-enable.

        Returns:
            The enriched ``TeamAgentSpec`` ready to build (``build_context`` set;
            assembly is fully declarative, no imperative post-processing).
        """
        from jiuwenswarm.agents.swarm import enrich_team_spec_for_swarm

        runtime_config = config_base if config_base is not None else get_config()
        await self._ensure_postgresql_for_leader(runtime_config)
        session_context: dict[str, Any] = {}
        if config_base is not None:
            session_context["config_base"] = runtime_config
        if sessions_root is not None:
            session_context["sessions_root"] = sessions_root
        spec, has_binding = await asyncio.to_thread(
            self._load_session_team_spec,
            session_id,
            requested_model_name=requested_model_name,
            requested_model_ref=requested_model_ref,
            **session_context,
        )
        if not has_binding:
            self._apply_session_scoped_team_name(spec, session_id=session_id)
        self.apply_team_plan_mode(spec, request_metadata=request_metadata)
        enrich_team_spec_for_swarm(
            spec,
            session_id=session_id,
            mode=mode,
            project_dir=project_dir,
            request_id=request_id,
            channel_id=channel_id,
            request_metadata=request_metadata,
            config_base=runtime_config,
        )
        if swarmflow_config is not None:
            # Apply only keys present on the session overlay. Missing keys keep
            # whatever ``config_loader`` already put on the team template
            # (enable_swarmflow / swarmflow_budget / worktree). Never treat an
            # absent key as "force false / clear".
            if "enable_swarmflow" in swarmflow_config:
                spec.enable_swarmflow = bool(swarmflow_config.get("enable_swarmflow"))
            if "swarmflow_budget" in swarmflow_config:
                budget = swarmflow_config.get("swarmflow_budget")
                # Only a positive int overrides the team template. None / 0 /
                # garbage must not clear ``spec.swarmflow_budget`` — callers
                # that mean "no session override" omit the key entirely.
                if isinstance(budget, int) and budget > 0:
                    spec.swarmflow_budget = budget
            # Session-level worktree gate: True arms the manager, False withholds
            # it, missing/None keeps the team config's worktree section.
            if "swarmflow_worktree" in swarmflow_config:
                worktree_flag = swarmflow_config.get("swarmflow_worktree")
                if worktree_flag is True:
                    if spec.worktree is None:
                        from openjiuwen.harness.tools.worktree import WorktreeConfig

                        spec.worktree = WorktreeConfig(enabled=True)
                    elif not spec.worktree.enabled:
                        spec.worktree = spec.worktree.model_copy(update={"enabled": True})
                elif worktree_flag is False:
                    spec.worktree = None
        return spec

    @staticmethod
    def apply_team_plan_mode(
        spec: TeamAgentSpec,
        *,
        request_metadata: dict[str, Any] | None,
    ) -> None:
        mode = str((request_metadata or {}).get("mode") or "").strip().lower()
        if mode == "team.plan":
            try:
                spec.enable_team_plan = True
            except (AttributeError, ValueError):
                object.__setattr__(spec, "enable_team_plan", True)

    async def prepare_runtime_activation(self, session_id: str, team_name: str) -> None:
        await self._ensure_runtime_not_stopping(session_id, team_name)
        if self._is_distributed_mode(get_config()):
            async with self._distributed_switch_lock:
                await self._wait_same_session_runner_runtime_released(session_id)
                await self._stop_stale_distributed_sessions(
                    session_id,
                    reason="switch runtime: ",
                )
                await self._ensure_runtime_not_stopping(session_id, team_name)
                self._pending_team_names[session_id] = team_name
                self.bump_session_runtime_epoch(session_id)
            return

        self._pending_team_names[session_id] = team_name
        self.bump_session_runtime_epoch(session_id)

    async def is_runtime_stopping(self, session_id: str, *, team_name: str | None = None) -> bool:
        """Include Runner-owned cleanup after a cancel caller has timed out."""
        if self.has_pending_cancel(session_id):
            return True
        team_name = team_name or self._lookup_session_team_name(session_id)
        if not team_name:
            return False
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        runtime_mgr = _runner_team_runtime_manager(GLOBAL_RUNNER)
        entry = await runtime_mgr.pool.get(team_name)
        return (
            entry is not None
            and entry.current_session_id == session_id
            and entry.state is RuntimeState.STOPPING
        )

    async def _ensure_runtime_not_stopping(self, session_id: str, team_name: str) -> None:
        if await self.is_runtime_stopping(session_id, team_name=team_name):
            raise RuntimeError("Team is still stopping; cannot start a new round")

    async def _wait_same_session_runner_runtime_released(
        self,
        session_id: str,
        *,
        timeout_sec: float = 5.0,
        poll_interval_sec: float = 0.1,
    ) -> None:
        """Before same-session rebuild, wait old Runner runtime/messager to stop."""
        if not self._is_distributed_mode(get_config()):
            return
        if not self.is_runtime_active(session_id):
            return
        if self.has_stream_task(session_id):
            return

        # Best-effort eager stop for the cached Runner-owned team agent transport.
        await self._stop_runner_team_agent_transport(session_id)

        team_name = self._resolve_session_team_name(session_id)
        if not team_name:
            return

        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        runtime_mgr = _runner_team_runtime_manager(GLOBAL_RUNNER)
        deadline = time.monotonic() + max(0.0, timeout_sec)
        while time.monotonic() < deadline:
            active_team = await runtime_mgr.pool.get(team_name)
            if active_team is None:
                logger.info(
                    "[TeamManager] same-session runtime released before rebuild: "
                    "session_id=%s team_name=%s",
                    session_id,
                    team_name,
                )
                return
            await asyncio.sleep(max(0.02, poll_interval_sec))

        logger.warning(
            "[TeamManager] same-session runtime still active before rebuild timeout: "
            "session_id=%s team_name=%s timeout=%.1fs",
            session_id,
            team_name,
            timeout_sec,
        )

    async def prepare_session_switch(
        self,
        target_session_id: str,
        reason: str = "",
        previous_session_id: str | None = None,
    ) -> None:
        """Enforce the distributed runtime's single-session switch policy.

        Local Runner-owned teams use session-scoped team names and may stay
        active concurrently. Distributed deployments retain the existing
        single-session behavior because their bootstrap resources are scoped to
        one active session per channel.
        """
        normalized_previous = str(previous_session_id or "").strip()
        pre_signaled_session_ids: set[str] = set()
        if normalized_previous and normalized_previous != target_session_id:
            await self.offload_session_kv_cache(
                normalized_previous,
                reason=f"{reason}session-switch",
            )
            pre_signaled_session_ids.add(normalized_previous)

        if not self._is_distributed_mode(get_config()):
            logger.info(
                "[TeamManager] %sprepare_session_switch skipped for local runtime target=%s",
                reason,
                target_session_id,
            )
            return

        async with self._distributed_switch_lock:
            await self._stop_stale_distributed_sessions(
                target_session_id,
                reason=reason,
                pre_signaled_session_ids=pre_signaled_session_ids,
            )

    async def offload_session_kv_cache(self, session_id: str, reason: str = "") -> bool:
        """Dispatch KVC offload for a Team session without changing runtime state."""
        return await kv_cache_hooks.dispatch_for_session(
            "offload",
            session_id=session_id,
            reason=reason,
            resolve_team_name=self._lookup_session_team_name,
        )

    async def prefetch_session_kv_cache(self, session_id: str, reason: str = "") -> bool:
        """Dispatch KVC prefetch for a historical Team session without resuming it."""
        return await kv_cache_hooks.dispatch_for_session(
            "prefetch",
            session_id=session_id,
            reason=f"{reason}history-resume",
            resolve_team_name=self._lookup_session_team_name,
        )

    async def _stop_stale_distributed_sessions(
        self,
        target_session_id: str,
        *,
        reason: str,
        pre_signaled_session_ids: set[str] | None = None,
    ) -> None:
        """Stop active or pending distributed sessions except the target."""
        stale_sessions = [
            session_id
            for session_id in self._active_team_names
            if session_id != target_session_id
        ]
        stale_sessions.extend(
            session_id
            for session_id in self._pending_team_names
            if session_id != target_session_id
        )
        logger.info(
            "[TeamManager] %sprepare_session_switch target=%s active=%s pending=%s stale=%s",
            reason,
            target_session_id,
            list(self._active_team_names),
            list(self._pending_team_names),
            list(dict.fromkeys(stale_sessions)),
        )

        already_signaled = pre_signaled_session_ids or set()
        for stale_session_id in dict.fromkeys(stale_sessions):
            if stale_session_id not in already_signaled:
                await self.offload_session_kv_cache(
                    stale_session_id,
                    reason=f"{reason}session-switch",
                )
            await self.stop_session_runtime(
                stale_session_id,
                reason=reason,
            )

    def commit_runtime_ready(self, session_id: str, team_name: str) -> None:
        self._active_team_names[session_id] = team_name
        self._pending_team_names.pop(session_id, None)
        self._initialized_sessions.add(session_id)
        logger.info(
            "[TeamManager] commit_runtime_ready session_id=%s team_name=%s active=%s pending=%s",
            session_id,
            team_name,
            list(self._active_team_names),
            list(self._pending_team_names),
        )

    def clear_pending_runtime(self, session_id: str) -> None:
        self._pending_team_names.pop(session_id, None)

    def clear_active_runtime(self, session_id: str) -> None:
        removed = self._active_team_names.pop(session_id, None)
        if removed is not None:
            logger.info(
                "[TeamManager] clear_active_runtime: session_id=%s team_name=%s remaining_active=%s",
                session_id, removed, list(self._active_team_names),
            )

    def _lookup_session_team_name(self, session_id: str) -> str | None:
        active_team_name = self._active_team_names.get(session_id)
        if active_team_name:
            return active_team_name
        pending_team_name = self._pending_team_names.get(session_id)
        if pending_team_name:
            return pending_team_name

        metadata = get_session_metadata(session_id)
        team_name = resolve_session_runtime_team_name(metadata)
        return team_name or None

    def _resolve_session_team_name(self, session_id: str) -> str | None:
        team_name = self._lookup_session_team_name(session_id)
        if team_name:
            return team_name

        logger.warning(
            "[TeamManager] failed to resolve team_name from active/pending/metadata: session_id=%s",
            session_id,
        )
        return None

    async def _resolve_resumable_runner_entry(self, session_id: str) -> tuple[str, Any] | None:
        """Return a same-session paused/running Runner pool entry when resumable."""
        team_name = self._lookup_session_team_name(session_id)
        if not team_name:
            return None

        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        runtime_mgr = _runner_team_runtime_manager(GLOBAL_RUNNER)
        entry = await runtime_mgr.pool.get(team_name)
        if entry is None or getattr(entry, "current_session_id", None) != session_id:
            return None
        # Trust the Runner pool over claw-local active/pending markers here.
        # The local markers can be stale after a team.plan round pauses on
        # exit_plan_mode, but the pool still owns the resumable runtime.
        if getattr(entry, "state", None) not in {RuntimeState.PAUSED, RuntimeState.RUNNING}:
            return None
        return team_name, entry

    async def has_resumable_runtime(self, session_id: str) -> bool:
        return await self._resolve_resumable_runner_entry(session_id) is not None

    async def session_has_runtime(self, session_id: str) -> bool:
        return (
            self.is_runtime_active(session_id)
            or self.is_runtime_pending(session_id)
            or self.has_stream_task(session_id)
            or await self.has_resumable_runtime(session_id)
        )

    def _restore_active_runtime(self, session_id: str, team_name: str) -> None:
        self._active_team_names[session_id] = team_name
        self._pending_team_names.pop(session_id, None)
        logger.info(
            "[TeamManager] restored resumable runtime: session_id=%s team_name=%s active=%s pending=%s",
            session_id,
            team_name,
            list(self._active_team_names),
            list(self._pending_team_names),
        )

    async def restore_resumable_runtime(self, session_id: str) -> bool:
        resolved = await self._resolve_resumable_runner_entry(session_id)
        if resolved is None:
            return False
        team_name, _entry = resolved
        self._restore_active_runtime(session_id, team_name)
        return True

    async def wait_for_resumable_runtime(
        self,
        session_id: str,
        *,
        timeout_sec: float = 1.0,
        poll_interval_sec: float = 0.05,
    ) -> bool:
        """Best-effort wait for a paused/running Runner pool entry to become resumable."""
        if self.is_runtime_active(session_id):
            return True
        if await self.restore_resumable_runtime(session_id):
            return True

        deadline = time.monotonic() + max(0.0, timeout_sec)
        sleep_sec = max(0.01, poll_interval_sec)
        while time.monotonic() < deadline:
            await asyncio.sleep(sleep_sec)
            if await self.restore_resumable_runtime(session_id):
                logger.info(
                    "[TeamManager] recovered resumable runtime after wait: session_id=%s",
                    session_id,
                )
                return True
        return self.is_runtime_active(session_id)

    @staticmethod
    def _resolve_delete_session_team_name(
        session_id: str,
        *,
        sessions_root: str | Path | None = None,
    ) -> str | None:
        if sessions_root is None:
            metadata = get_session_metadata(session_id)
        else:
            metadata = get_session_metadata(session_id, sessions_root=sessions_root)
        team_name = resolve_session_runtime_team_name(metadata)
        if team_name:
            return team_name

        logger.warning(
            "[TeamManager] failed to resolve delete team_name from metadata: session_id=%s",
            session_id,
        )
        return None


    @staticmethod
    def _is_postgresql_storage(team_cfg: dict[str, Any]) -> bool:
        return is_postgresql_storage(team_cfg)

    @staticmethod
    def _extract_pg_endpoint(team_cfg: dict[str, Any]) -> tuple[str, int]:
        return extract_pg_endpoint(team_cfg)

    @staticmethod
    async def _run_command(*args: str) -> tuple[int, str]:
        return await run_command(*args, subprocess_timeout_sec=_SUBPROCESS_TIMEOUT_SEC)

    async def _is_pg_available(self, host: str, port: int) -> bool:
        return await is_pg_available(host, port, subprocess_timeout_sec=_SUBPROCESS_TIMEOUT_SEC)

    async def _try_start_pg_cluster(self) -> bool:
        return await try_start_pg_cluster(subprocess_timeout_sec=_SUBPROCESS_TIMEOUT_SEC)

    async def _ensure_postgresql_for_leader(self, config_base: dict[str, Any]) -> None:
        await ensure_postgresql_for_leader(
            config_base,
            subprocess_timeout_sec=_SUBPROCESS_TIMEOUT_SEC,
            post_start_ready_max_sec=_PG_POST_START_READY_MAX_SEC,
            post_start_ready_init_sleep=_PG_POST_START_READY_INIT_SLEEP,
            post_start_ready_max_sleep=_PG_POST_START_READY_MAX_SLEEP,
            post_start_ready_backoff=_PG_POST_START_READY_BACKOFF,
            post_start_log_every_sec=_PG_POST_START_LOG_EVERY_SEC,
        )


    async def reload_team_skill_views(self, session_id: str | None = None) -> int:
        """Re-scan the shared Skill library for live team members.

        Skills live in exactly one physical library and each member is narrowed
        by its ``skills-visibility.json`` document, so a library or metadata
        change needs no fan-out: the only stale thing is each running member's
        in-memory Skill rail.

        Args:
            session_id: Restrict the reload to one session; ``None`` reloads
                every tracked session.

        Returns:
            Number of Skill rails reloaded across the visited agents.
        """
        from jiuwenswarm.agents.harness.team.rails.team_skill_library_reload_rail import (
            reload_agent_skill_views,
        )

        if session_id is None:
            sessions = list(self._team_live_rails)
        else:
            sessions = [session_id]

        visited: set[int] = set()
        reloaded = 0
        for current_session in sessions:
            for agent, _rail in list(self._team_live_rails.get(current_session, [])):
                if agent is None or id(agent) in visited:
                    continue
                visited.add(id(agent))
                reloaded += await reload_agent_skill_views(agent)
        logger.info(
            "[TeamManager] reloaded team skill views: session_id=%s agents=%d rails=%d",
            session_id,
            len(visited),
            reloaded,
        )
        return reloaded


    async def create_team(
        self,
        session_id: str,
        deep_agent: DeepAgent,
        *,
        params: TeamBootstrapParams | None = None,
    ) -> TeamAgent:
        """Build an auxiliary TeamAgent for distributed teammate bootstrap.

        Local leader requests are built and owned by Runner's TeamRuntimePool;
        they must not use this cache.
        """
        bootstrap = params or TeamBootstrapParams()
        config_base = get_config()
        await self._ensure_postgresql_for_leader(config_base)
        logger.info("[TeamManager] building TeamAgentSpec: session_id=%s", session_id)
        load_kwargs: dict[str, Any] = {}
        if bootstrap.sessions_root is not None:
            load_kwargs["sessions_root"] = bootstrap.sessions_root
        spec, has_binding = await asyncio.to_thread(
            self._load_session_team_spec,
            session_id,
            **load_kwargs,
        )
        if not has_binding:
            self._apply_session_scoped_team_name(
                spec,
                session_id=session_id,
            )

        resolved_mode = str((bootstrap.request_metadata or {}).get("mode") or "").strip()
        # Provider-based assembly: source every member capability from the shared
        # config source, no pre-built parent DeepAgent / customizer. Mirrors
        # get_swarm_enriched_team_spec so a team rebuilt here (e.g. the distributed
        # teammate's auxiliary leader) carries provider declarations plus the
        # serializable build_context_seed.
        from jiuwenswarm.agents.swarm import enrich_team_spec_for_swarm

        self.apply_team_plan_mode(spec, request_metadata=bootstrap.request_metadata)
        from jiuwenswarm.server.runtime.tenant_context import (
            bind_jiuwenclaw_workspace,
            reset_tenant_workspace_dirs,
        )

        workspace_tokens = (
            bind_jiuwenclaw_workspace(bootstrap.agent_workspace)
            if bootstrap.agent_workspace
            else None
        )
        try:
            enrich_team_spec_for_swarm(
                spec,
                session_id=session_id,
                mode=resolved_mode,
                project_dir=(bootstrap.request_metadata or {}).get("project_dir"),
                request_id=bootstrap.request_id,
                channel_id=bootstrap.channel_id,
                request_metadata=bootstrap.request_metadata,
            )
        finally:
            if workspace_tokens is not None:
                reset_tenant_workspace_dirs(workspace_tokens)

        logger.info("[TeamManager] TeamAgentSpec ready: team_name=%s", spec.team_name)

        token = set_session_id(session_id)
        try:
            logger.info("[TeamManager] creating TeamAgent from spec")
            team_agent = spec.build()
            team_agent.channel_id = bootstrap.channel_id  # 记录 channel，供 _destroy_other_sessions 按 channel 隔离
            self._team_agents[session_id] = team_agent
            # After build, initialize team shared skill links.

            if self._is_distributed_mode(config_base):
                try:
                    from jiuwenswarm.agents.harness.team.remote_member_bootstrap import (
                        attach_build_team_post_tool_registration_hook,
                        attach_clean_team_distributed_teardown_wrapper,
                        attach_distributed_local_spawn_guard,
                        attach_remote_bootstrap_ack_listener,
                        attach_shutdown_member_remote_cleanup_wrapper,
                    )

                    attach_distributed_local_spawn_guard(
                        team_agent,
                        session_id=session_id,
                        channel_id=bootstrap.channel_id,
                    )
                    attach_build_team_post_tool_registration_hook(
                        team_agent,
                        session_id=session_id,
                        channel_id=bootstrap.channel_id,
                    )
                    attach_shutdown_member_remote_cleanup_wrapper(
                        team_agent,
                        session_id=session_id,
                        channel_id=bootstrap.channel_id,
                        sessions_root=bootstrap.sessions_root,
                    )
                    attach_clean_team_distributed_teardown_wrapper(
                        team_agent,
                        session_id=session_id,
                        channel_id=bootstrap.channel_id,
                    )
                    attach_remote_bootstrap_ack_listener(
                        team_agent,
                        session_id=session_id,
                        channel_id=bootstrap.channel_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "[TeamManager] remote_member_bootstrap wrapper attach failed: %s",
                        exc,
                    )
            logger.info(
                "[TeamManager] Team created: session_id=%s, team_name=%s",
                session_id,
                spec.team_name,
            )
            return team_agent
        finally:
            reset_session_id(token)

    async def get_or_create_team(
        self,
        session_id: str,
        deep_agent: DeepAgent,
        *,
        params: TeamBootstrapParams | None = None,
    ) -> TeamAgent:
        """Return the distributed bootstrap TeamAgent for a session.

        This cache is only used by remote member bootstrap on distributed
        teammate processes. Distributed channels intentionally retain a single
        cached session and destroy the previous auxiliary TeamAgent on switch.
        """
        async with self._bootstrap_lock:
            team_agent = self._team_agents.get(session_id)
            if team_agent is not None:
                return team_agent

            bootstrap = params or TeamBootstrapParams()
            await self._destroy_other_sessions(session_id, bootstrap.channel_id)
            return await self.create_team(
                session_id,
                deep_agent,
                params=bootstrap,
            )

    async def get_active_steering_leader(self, session_id: str) -> Any | None:
        """Look up the existing Runner leader; never restore or build a team."""
        team_name = self.get_active_team_name(session_id)
        if not team_name:
            return None
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        runtime_manager = vars(GLOBAL_RUNNER).get("_team_runtime_manager")
        if runtime_manager is None:
            return None
        active = await runtime_manager.pool.get(team_name)
        if active is None:
            return None
        return active.agent

    async def interact(self, session_id: str, user_input: Any) -> tuple[bool, str | None]:
        try:
            if await self.is_runtime_stopping(session_id):
                return False, "stopping"
            if not self.is_runtime_active(session_id):
                restored = await self.wait_for_resumable_runtime(session_id)
                if restored:
                    logger.info(
                        "[TeamManager] interact restored paused runtime before delivery: session_id=%s",
                        session_id,
                    )

            team_name = self.get_active_team_name(session_id)
            if not team_name:
                logger.warning(
                    "[TeamManager] interact ignored for non-active team session: "
                    "session_id=%s active_sessions=%s reason=not_active",
                    session_id,
                    list(self._active_team_names),
                )
                return False, "not_active"

            # Last stop before the message enters the team runner interact path.
            server_logger.info(
                "[AgentServer] team message entering runner interact: session_id=%s team=%s payload=%s",
                session_id,
                team_name,
                _safe_payload_preview(user_input),
            )
            result = await Runner.interact_agent_team(
                user_input,
                team_name=team_name,
                session_id=session_id,
            )
            if not result:
                reason = getattr(result, "reason", None) or "runner_failed"
                logger.warning(
                    "[TeamManager] interact failed against runner runtime: session_id=%s team=%s reason=%s",
                    session_id,
                    team_name,
                    reason,
                )
                return False, reason
            return True, None
        except Exception as exc:
            logger.error("[TeamManager] interact failed: session_id=%s, error=%s", session_id, exc)
            return False, "exception"

    # TeamSkillEvolutionRail accessors.

    def get_team_skill_rail(self, session_id: str) -> Any | None:
        return self._team_skill_rails.get(session_id)

    def get_team_skill_create_rail(self, session_id: str) -> Any | None:
        return self._team_skill_create_rails.get(session_id)

    def find_team_skill_rail_for_request(self, request_id: str) -> Any | None:
        """Find the TeamSkillEvolutionRail that owns a pending approval with this request_id."""
        for rail in self._team_skill_rails.values():
            if request_id in getattr(rail, "_pending_approval_snapshots", {}):
                return rail
            if request_id in getattr(rail, "_pending_governance", {}):
                return rail
        return None

    async def drain_team_skill_events(self, session_id: str) -> list[dict]:
        """Drain buffered approval events from this session's TeamSkillEvolutionRail."""
        rail = self._team_skill_rails.get(session_id)
        if rail is None:
            return []
        return await rail.drain_pending_approval_events()

    def _track_evolution_session(self, session_id: str) -> _TeamEvolutionSession:
        owner = resolve_env_ns()
        state = self._team_evolution_sessions.get(session_id)
        if state is None or state.owner != owner:
            state = _TeamEvolutionSession(owner)
            self._team_evolution_sessions[session_id] = state
        return state

    def register_team_skill_rail(self, session_id: str, rail: Any) -> None:
        """Register a TeamSkillEvolutionRail instance for the given session."""
        policy = self._track_evolution_session(session_id).leader_triggers
        if policy is not None:
            rail.signal_trigger, rail.review_trigger = policy
        self._team_skill_rails[session_id] = rail

    def register_team_member_skill_evolution_rail(self, session_id: str, rail: Any) -> None:
        """Register a member SkillEvolutionRail instance for hot config updates."""
        rails = self._team_member_skill_evolution_rails.setdefault(session_id, [])
        if rail not in rails:
            rails.append(rail)

    def register_team_skill_create_rail(self, session_id: str, rail: Any) -> None:
        """Register a TeamSkillCreateRail instance for hot config updates."""
        self._track_evolution_session(session_id)
        self._team_skill_create_rails[session_id] = rail

    def register_team_rail_context(self, session_id: str, context: TeamRailMountContext) -> None:
        """Register session context needed to rebuild missing team rails."""
        if getattr(context.member_info, "role", None) == "leader":
            self._track_evolution_session(session_id)
            self._team_rail_contexts[session_id] = context

    def get_team_rail_context(self, session_id: str) -> TeamRailMountContext | None:
        """Return the stored leader rail mount context for a session."""
        return self._team_rail_contexts.get(session_id)

    def register_team_live_rail(self, session_id: str, agent: Any, rail: Any) -> None:
        """Remember a live rail owner so hot reload can unregister mounted rails."""
        rails = self._team_live_rails.setdefault(session_id, [])
        entry = (agent, rail)
        if entry not in rails:
            rails.append(entry)

    def _clear_team_rail_registries(self, session_id: str) -> None:
        self._team_evolution_sessions.pop(session_id, None)
        self._team_skill_rails.pop(session_id, None)
        self._team_member_skill_evolution_rails.pop(session_id, None)
        self._team_skill_create_rails.pop(session_id, None)
        self._team_rail_contexts.pop(session_id, None)
        self._team_live_rails.pop(session_id, None)

    async def _cancel_team_evolution_watcher(self, session_id: str) -> None:
        watcher_task = self._team_evolution_watchers.pop(session_id, None)
        if watcher_task and not watcher_task.done():
            watcher_task.cancel()
            try:
                await watcher_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning(
                    "[TeamManager] evolution watcher stop failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

    async def _unregister_live_rail(self, session_id: str, rail: Any) -> None:
        live_rails = self._team_live_rails.get(session_id, [])
        remaining: list[tuple[Any, Any]] = []
        for agent, live_rail in live_rails:
            if live_rail is not rail:
                remaining.append((agent, live_rail))
                continue
            unregister = getattr(agent, "unregister_rail", None)
            if callable(unregister):
                try:
                    result = unregister(live_rail)
                    if hasattr(result, "__await__"):
                        await result
                except Exception as exc:
                    logger.warning(
                        "[TeamManager] live rail unregister failed: session_id=%s rail=%s error=%s",
                        session_id,
                        type(live_rail).__name__,
                        exc,
                    )
        if remaining:
            self._team_live_rails[session_id] = remaining
        else:
            self._team_live_rails.pop(session_id, None)

    def _build_and_mount_member_rails_for_context(
        self,
        session_id: str,
        context: TeamRailMountContext,
        *,
        mount_team_skill_rail: bool,
        mount_team_skill_create_rail: bool,
        mount_skill_evolution_rail: bool,
    ) -> tuple[Any | None, Any | None]:
        """Rebuild team rails for a session using the stored mount context."""
        latest_config = get_config()
        context.team_workspace.config = latest_config
        member_rails = build_member_rails(
            member_info=context.member_info,
            runtime=context.runtime,
            team_workspace=context.team_workspace,
        )
        team_skill_rail: Any | None = None
        team_skill_create_rail: Any | None = None
        for rail in member_rails:
            if isinstance(rail, TeamSkillEvolutionRail) and mount_team_skill_rail:
                context.agent.add_rail(rail)
                self.register_team_live_rail(session_id, context.agent, rail)
                team_skill_rail = rail
            elif isinstance(rail, SkillEvolutionRail) and mount_skill_evolution_rail:
                context.agent.add_rail(rail)
                self.register_team_member_skill_evolution_rail(session_id, rail)
            elif isinstance(rail, TeamSkillCreateRail) and mount_team_skill_create_rail:
                context.agent.add_rail(rail)
                self.register_team_live_rail(session_id, context.agent, rail)
                team_skill_create_rail = rail

        if team_skill_rail is not None:
            self.register_team_skill_rail(session_id, team_skill_rail)
        if team_skill_create_rail is not None:
            self.register_team_skill_create_rail(session_id, team_skill_create_rail)
        return team_skill_rail, team_skill_create_rail

    def _evolution_sessions(self, session_id: str | None) -> dict[str, _TeamEvolutionSession]:
        owner = resolve_env_ns()
        return {
            sid: state for sid, state in self._team_evolution_sessions.items()
            if state.owner == owner and (session_id is None or sid == session_id)
        }

    def update_leader_evolution_triggers(
        self, config: dict[str, Any] | None, *, session_id: str | None = None, catalog_sync: bool = False,
    ) -> None:
        """Apply the active tenant's policy to its mounted leaders, including idle teams."""
        signal_trigger = get_team_evolution_signal_trigger_enabled(config)
        review_trigger = get_evolution_review_trigger_enabled(config)
        for sid, state in self._evolution_sessions(session_id).items():
            rail = self.get_team_skill_rail(sid)
            if rail is None:
                continue
            # Catalog sync historically leaves personal leaders alone. Restore only a disabled leader.
            if catalog_sync and signal_trigger and getattr(rail, "signal_trigger", True):
                continue
            state.leader_triggers = signal_trigger, review_trigger
            rail.signal_trigger = signal_trigger
            rail.review_trigger = review_trigger

    async def update_evolution_config(
        self, config: dict[str, Any] | None, *, session_id: str | None = None,
    ) -> None:
        """Hot-update the requested session or the active tenant's teams."""
        self.update_leader_evolution_triggers(config, session_id=session_id)
        sessions = self._evolution_sessions(session_id)
        skill_create_enabled = get_skill_create_enabled(config)

        if not skill_create_enabled:
            for session_id, rail in list(self._team_skill_create_rails.items()):
                if session_id not in sessions:
                    continue
                await self._unregister_live_rail(session_id, rail)
                self._team_skill_create_rails.pop(session_id, None)
            return

        for session_id, context in list(self._team_rail_contexts.items()):
            if session_id not in sessions or session_id in self._team_skill_create_rails:
                continue
            self._build_and_mount_member_rails_for_context(
                session_id,
                context,
                mount_team_skill_rail=False,
                mount_team_skill_create_rail=True,
                mount_skill_evolution_rail=False,
            )

    async def destroy_team(self, session_id: str) -> bool:
        async with self._bootstrap_lock:
            return await self._destroy_team(session_id)

    async def _destroy_other_sessions(self, current_session_id: str, channel_id: str | None = None) -> None:
        """Destroy stale distributed bootstrap TeamAgents on session switch.

        按 channel_id 过滤：singleton 模式下多个 channel 共享同一个 TeamManager，
        只销毁同 channel 的旧 session，不影响其他 channel 正在运行的 team 实例。
        """
        stale_session_ids = []
        for sid, agent in self._team_agents.items():
            if sid != current_session_id and (
                channel_id is None or getattr(agent, 'channel_id', None) == channel_id
            ):
                stale_session_ids.append(sid)
        for stale_session_id in stale_session_ids:
            await self._destroy_team(stale_session_id)

    async def _destroy_team(self, session_id: str) -> bool:
        await self._cleanup_runtime_locals(session_id)

        team_agent = self._team_agents.pop(session_id, None)
        cleaned = False
        try:
            if team_agent is None:
                logger.info("[TeamManager] no in-memory team for session_id=%s", session_id)
                return False

            token = set_session_id(session_id)
            try:
                try:
                    cleaned = await team_agent.destroy_team(force=True)
                finally:
                    await release_a2x_reservations_for_session(session_id, team_agent=team_agent)
                    await _stop_team_messager(team_agent, session_id=session_id)
            finally:
                reset_session_id(token)

            logger.info(
                "[TeamManager] Team cleaned via core API: session_id=%s cleaned=%s",
                session_id,
                cleaned,
            )
        except Exception as exc:
            logger.error(
                "[TeamManager] destroy team failed: session_id=%s error=%s",
                session_id,
                exc,
            )

        return cleaned

    async def cleanup_all(self) -> None:
        async with self._bootstrap_lock:
            session_ids = list(self._team_agents.keys())
            for session_id in session_ids:
                await self._destroy_team(session_id)
            logger.info("[TeamManager] all teams cleaned")

    def get_team_agent(self, session_id: str) -> TeamAgent | None:
        """Return the live Team leader for either supported runtime path."""
        return self._team_agents.get(session_id) or self._runner_team_agents.get(session_id)

    def _lookup_cached_team_agent(self, session_id: str) -> TeamAgent | None:
        """Return the live TeamAgent if this process still holds one."""
        return self._runner_team_agents.get(session_id) or self._team_agents.get(session_id)

    async def _lookup_runner_pool_team_agent(self, session_id: str) -> TeamAgent | None:
        """Return the Runner-owned TeamAgent still bound to this session.

        Non-distributed mode never fills ``_runner_team_agents`` (those hooks
        are skipped). The live NativeHarness interrupt still sits on the
        pooled TeamAgent, so cancel settle must look there before stop.
        """
        try:
            from openjiuwen.core.runner.runner import GLOBAL_RUNNER

            runtime_mgr = _runner_team_runtime_manager(GLOBAL_RUNNER)
            pool = getattr(runtime_mgr, "pool", None)
            if pool is None:
                return None
            teams_for_session = getattr(pool, "teams_for_session", None)
            if callable(teams_for_session):
                for entry in await teams_for_session(session_id):
                    agent = getattr(entry, "agent", None)
                    if agent is not None:
                        return agent
            team_name = self._lookup_session_team_name(session_id)
            if not team_name:
                return None
            getter = getattr(pool, "get", None)
            if not callable(getter):
                return None
            entry = await getter(team_name)
            if entry is None:
                return None
            current_session_id = getattr(entry, "current_session_id", None)
            if current_session_id not in {None, session_id}:
                return None
            return getattr(entry, "agent", None)
        except Exception:
            logger.debug(
                "[TeamManager] runner pool team agent lookup failed: session_id=%s",
                session_id,
                exc_info=True,
            )
            return None

    async def _resolve_live_team_agent(self, session_id: str) -> TeamAgent | None:
        """Prefer a cached TeamAgent, then the still-pooled Runner owner."""
        cached = self._lookup_cached_team_agent(session_id)
        if cached is not None:
            return cached
        return await self._lookup_runner_pool_team_agent(session_id)

    async def _settle_live_cancelled_permission_interrupt(
        self,
        session_id: str,
        team_agent: TeamAgent | None,
        *,
        language: str,
    ) -> None:
        """Best-effort live confirm-HITL settle before the runtime is torn down."""
        if team_agent is None:
            logger.info(
                "[TeamManager] live confirm interrupt settle skipped: "
                "session_id=%s reason=no_live_team_agent",
                session_id,
            )
            return
        try:
            from jiuwenswarm.server.runtime.session.permission_interrupt_cancel import (
                settle_live_cancelled_confirm_interrupt,
            )

            settled = await settle_live_cancelled_confirm_interrupt(
                team_agent,
                language=language,
            )
            if settled:
                logger.info(
                    "[TeamManager] settled live confirm interrupt before cancel: "
                    "session_id=%s",
                    session_id,
                )
            else:
                logger.info(
                    "[TeamManager] live confirm interrupt settle skipped: "
                    "session_id=%s reason=not_confirm_or_no_session",
                    session_id,
                )
        except Exception:
            logger.warning(
                "[TeamManager] live confirm interrupt settle failed: session_id=%s",
                session_id,
                exc_info=True,
            )

    async def _settle_persisted_cancelled_permission_interrupt(
        self,
        session_id: str,
        *,
        card: Any | None,
        language: str,
    ) -> None:
        """Clear a leftover confirm interrupt from the checkpoint after cancel."""
        try:
            from jiuwenswarm.server.runtime.session.permission_interrupt_cancel import (
                settle_persisted_cancelled_confirm_interrupt,
            )

            settled = await settle_persisted_cancelled_confirm_interrupt(
                session_id,
                card=card,
                language=language,
            )
            if settled:
                logger.info(
                    "[TeamManager] settled persisted confirm interrupt after cancel: "
                    "session_id=%s",
                    session_id,
                )
            else:
                logger.info(
                    "[TeamManager] persisted confirm interrupt settle skipped: "
                    "session_id=%s reason=session_missing_or_not_confirm",
                    session_id,
                )
        except Exception:
            logger.warning(
                "[TeamManager] persisted confirm interrupt settle failed: session_id=%s",
                session_id,
                exc_info=True,
            )

    def get_monitor_handler(self, session_id: str) -> TeamMonitorHandler | None:
        return self._team_monitors.get(session_id)

    def register_monitor(self, session_id: str, handler: TeamMonitorHandler) -> None:
        self._team_monitors[session_id] = handler

    def register_workflow_handler(self, session_id: str, handler: Any) -> None:
        self._workflow_handlers[session_id] = handler

    def get_workflow_handler(self, session_id: str) -> Any | None:
        return self._workflow_handlers.get(session_id)

    def pop_workflow_handler(self, session_id: str) -> Any | None:
        return self._workflow_handlers.pop(session_id, None)

    def register_stream_task(self, session_id: str, task: asyncio.Task) -> None:
        # 新回合开始：上一轮的中断终态记录不再有效，清除以免把后续正常退出
        # 误判为中断。
        self.clear_session_terminal_state(session_id)
        self._stream_tasks[session_id] = task

    def _has_local_team_runtime(self, session_id: str) -> bool:
        """Return whether the session should use the legacy in-memory TeamAgent path."""
        return self._is_distributed_mode(get_config()) and session_id in self._team_agents

    async def attach_distributed_hooks_for_runner_runtime(
        self,
        team_name: str,
        session_id: str,
        channel_id: str | None = None,
    ) -> bool:
        """Attach distributed bootstrap hooks to Runner-owned TeamAgent.

        When team streaming uses Runner.run_agent_team_streaming(), the actual
        TeamAgent is created and cached by openjiuwen TeamRuntimeManager pool,
        not by TeamManager.create_team(). This method retrieves the Runner-owned
        TeamAgent from GLOBAL_RUNNER's pool and attaches distributed hooks.

        Args:
            team_name: Team name to look up in Runner pool.
            session_id: Session identifier for hook context.
            channel_id: Channel identifier for hook context.

        Returns:
            True if hooks attached successfully, False otherwise.
        """
        config_base = get_config()
        if not self._is_distributed_mode(config_base):
            logger.debug(
                "[TeamManager] non-distributed mode; skip Runner runtime hooks "
                "team_name=%s session_id=%s",
                team_name,
                session_id,
            )
            return False

        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        runtime_mgr = _runner_team_runtime_manager(GLOBAL_RUNNER)
        active_team = await runtime_mgr.pool.get(team_name)
        if active_team is None:
            logger.warning(
                "[TeamManager] Runner pool has no active team for distributed hooks "
                "team_name=%s session_id=%s",
                team_name,
                session_id,
            )
            return False

        team_agent = active_team.agent
        if team_agent is None:
            logger.warning(
                "[TeamManager] ActiveTeam has no agent instance for distributed hooks "
                "team_name=%s session_id=%s",
                team_name,
                session_id,
            )
            return False

        self._runner_team_agents[session_id] = team_agent

        try:
            from jiuwenswarm.agents.harness.team.remote_member_bootstrap import (
                attach_build_team_post_tool_registration_hook,
                attach_clean_team_distributed_teardown_wrapper,
                attach_distributed_local_spawn_guard,
                attach_remote_bootstrap_ack_listener,
                attach_shutdown_member_remote_cleanup_wrapper,
            )

            attach_distributed_local_spawn_guard(
                team_agent,
                session_id=session_id,
                channel_id=channel_id,
            )
            attach_build_team_post_tool_registration_hook(
                team_agent,
                session_id=session_id,
                channel_id=channel_id,
            )
            attach_shutdown_member_remote_cleanup_wrapper(
                team_agent,
                session_id=session_id,
                channel_id=channel_id,
            )
            attach_clean_team_distributed_teardown_wrapper(
                team_agent,
                session_id=session_id,
                channel_id=channel_id,
            )
            attach_remote_bootstrap_ack_listener(
                team_agent,
                session_id=session_id,
                channel_id=channel_id,
            )
            logger.info(
                "[TeamManager] distributed hooks attached to Runner-owned TeamAgent "
                "team_name=%s session_id=%s channel_id=%s",
                team_name,
                session_id,
                channel_id,
            )
            return True
        except Exception as exc:
            logger.warning(
                "[TeamManager] distributed hooks attach failed for Runner-owned TeamAgent "
                "team_name=%s session_id=%s error=%s",
                team_name,
                session_id,
                exc,
            )
            return False

    async def _stop_local_team_runtime(self, session_id: str, team_agent: TeamAgent) -> bool:
        stopped = False
        stop_coordination = getattr(team_agent, "stop_coordination", None) or getattr(
            team_agent,
            "_stop_coordination",
            None,
        )
        if callable(stop_coordination):
            try:
                await stop_coordination()
                stopped = True
            except Exception as exc:
                logger.warning(
                    "[TeamManager] stop local team coordination failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

        try:
            await release_a2x_reservations_for_session(session_id, team_agent=team_agent)
        except Exception as exc:
            logger.warning(
                "[TeamManager] release A2X reservations failed: session_id=%s error=%s",
                session_id,
                exc,
            )
        try:
            await _stop_team_messager(team_agent, session_id=session_id)
        except Exception as exc:
            logger.warning(
                "[TeamManager] stop local team messager failed: session_id=%s error=%s",
                session_id,
                exc,
            )
        return stopped

    async def _stop_runner_team_agent_transport(self, session_id: str) -> None:
        if not self._is_distributed_mode(get_config()):
            self._runner_team_agents.pop(session_id, None)
            return

        team_agent = self._runner_team_agents.pop(session_id, None)
        if team_agent is None:
            return

        stop_coordination = getattr(team_agent, "stop_coordination", None)
        if callable(stop_coordination):
            try:
                await stop_coordination()
            except Exception as exc:
                logger.warning(
                    "[TeamManager] stop Runner-owned team coordination failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

        try:
            await _stop_team_messager(team_agent, session_id=session_id)
        except Exception as exc:
            logger.warning(
                "[TeamManager] stop Runner-owned team messager failed: session_id=%s error=%s",
                session_id,
                exc,
            )

    async def _dispatch_swarmflow_controller(
        self,
        session_id: str,
        *,
        action: Literal["pause", "stop"],
    ) -> None:
        """Drive the session's BackgroundTaskController for every swarmflow run.

        Team lifecycle teardown is the single point that must do this, or a
        paused/destroyed team leaves dangling handles still burning tokens.
        Pause keeps the relaunch ticket (resumable); stop drops it (seal).

        The controller only returns once each cancelled task has unwound, i.e.
        the engine has written the pause/seal record and emitted the terminal
        progress event — so the workflow handler (still alive at this point)
        has it in its queue before anything tears the harness down.
        """
        controller = self.get_background_task_controller(session_id)
        try:
            if action == "pause":
                await pause_background_tasks(controller, None)
            else:
                await stop_background_tasks(controller, None)
        except Exception as exc:
            logger.warning(
                "[TeamManager] background task controller dispatch failed: "
                "session_id=%s action=%s error=%s",
                session_id,
                action,
                exc,
            )

    async def _pause_swarmflow_runs(self, session_id: str) -> None:
        """Park every active swarmflow run (idempotent for already-paused ones)."""
        await self._dispatch_swarmflow_controller(session_id, action="pause")

    async def _cleanup_runtime_locals(
        self, session_id: str, *, finalize_workflows: bool = True
    ) -> None:
        # Detach this generation's resources before the first slow await.
        # A late cleanup must never pop resources registered by a newer round.
        target_epoch = self.get_session_runtime_epoch(session_id)
        watcher_task = self._team_evolution_watchers.pop(session_id, None)
        stream_task = self._stream_tasks.pop(session_id, None)
        # finalize_workflows=False is the pause path: the team comes back in
        # this process and resumes against the same tickets, so the controller
        # must survive. Every other teardown is final.
        if finalize_workflows:
            self._background_task_controllers.pop(session_id, None)
        monitor_handler = self._team_monitors.pop(session_id, None)
        # Pause parks the runtime in place: keep the stopped workflow handler
        # registered so wake remount can migrate in-memory runs and team-event
        # dedup tables (seen_phase / seen_agent / spawned_members). Final
        # teardown pops it so nothing is left dangling.
        if finalize_workflows:
            workflow_handler = self.pop_workflow_handler(session_id)
        else:
            workflow_handler = self.get_workflow_handler(session_id)
        if watcher_task and not watcher_task.done():
            watcher_task.cancel()
            try:
                await watcher_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning(
                    "[TeamManager] evolution watcher stop failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

        if stream_task and not stream_task.done():
            stream_task.cancel()
            try:
                await stream_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning(
                    "[TeamManager] stream stop failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

        if monitor_handler is not None:
            try:
                await monitor_handler.stop()
            except Exception as exc:
                logger.warning(
                    "[TeamManager] monitor stop failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

        if workflow_handler is not None:
            try:
                # On non-resumable teardown the team runtime (and the swarmflow
                # background task it drives) is gone, so no further workflow
                # events can arrive — finalize any still-running run to a
                # terminal status before stopping, otherwise the checkpoint
                # would keep it 'running' forever. Pause keeps the runtime
                # parked and resumable in place, so it opts out.
                if finalize_workflows:
                    workflow_handler.finalize_pending_runs()
                await workflow_handler.stop()
                logger.info(
                    "[WF_DBG cleanup] workflow handler stopped: session_id=%s "
                    "finalized=%s",
                    session_id,
                    finalize_workflows,
                )
            except Exception as exc:
                logger.warning(
                    "[WF_DBG cleanup] workflow handler stop failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )

        if self._is_current_runtime_epoch(session_id, target_epoch):
            self._clear_team_rail_registries(session_id)

    async def _stop_runner_team_runtime(
        self, session_id: str, team_name: str, caller: str
    ) -> bool:
        """Stop Runner-owned team runtime, with proper cancellation and error handling.

        Args:
            session_id: The session ID
            team_name: The team name to stop
            caller: Caller identifier for logging (e.g., "cancel", "terminate", "pause")

        Returns:
            True if stopped, False if absent. Stop failures propagate to callers.
        """
        try:
            result = await Runner.stop_agent_team(
                team_name=team_name,
                session_id=session_id,
            )
            logger.info(
                "[TeamManager] %s: Runner pool entry removed: "
                "session_id=%s team_name=%s",
                caller,
                session_id,
                team_name,
            )
            return result
        except asyncio.CancelledError:
            logger.warning(
                "[TeamManager] %s: Runner stop cancelled: "
                "session_id=%s team_name=%s",
                caller,
                session_id,
                team_name,
            )
            raise
        except Exception as exc:
            logger.warning(
                "[TeamManager] %s: Runner stop failed: "
                "session_id=%s team_name=%s error=%s",
                caller,
                session_id,
                team_name,
                exc,
            )
            raise

    async def _finalize_runtime_cleanup(self, session_id: str, caller: str) -> None:
        """Finalize runtime cleanup: cleanup locals and clear active/pending registrations."""
        target_epoch = self.get_session_runtime_epoch(session_id)
        logger.info(
            "[TeamManager] %s: executing cleanup, session_id=%s",
            caller,
            session_id,
        )
        cleanup_t0 = time.perf_counter()
        await self._cleanup_runtime_locals(session_id)
        if caller == "cancel":
            logger.info(
                "[TeamManager] lifecycle_timing cancel cleanup_locals duration_ms=%.0f",
                (time.perf_counter() - cleanup_t0) * 1000,
            )
        if not self._is_current_runtime_epoch(session_id, target_epoch):
            return
        logger.info(
            "[TeamManager] %s: cleanup done, clearing active, session_id=%s",
            caller,
            session_id,
        )
        self.clear_active_runtime(session_id)
        self.clear_pending_runtime(session_id)
        logger.info(
            "[TeamManager] %s: clear done, session_id=%s",
            caller,
            session_id,
        )

    async def _wait_for_stream_task_exit(
        self,
        session_id: str,
        *,
        timeout_sec: float = _TEAM_STREAM_EXIT_GRACE_TIMEOUT_SEC,
    ) -> bool:
        """Wait briefly for a team stream task to finish its own cleanup."""
        stream_task = self._stream_tasks.get(session_id)
        if stream_task is None or stream_task.done():
            return True

        try:
            await asyncio.wait_for(
                asyncio.shield(stream_task),
                timeout=timeout_sec,
            )
            logger.info(
                "[TeamManager] stream task exited within grace timeout: "
                "session_id=%s timeout_sec=%.1f",
                session_id,
                timeout_sec,
            )
            return True
        except asyncio.TimeoutError:
            logger.warning(
                "[TeamManager] stream task did not exit within grace timeout: "
                "session_id=%s timeout_sec=%.1f; cancelling during cleanup",
                session_id,
                timeout_sec,
            )
            return False
        except asyncio.CancelledError:
            if stream_task.done() and stream_task.cancelled():
                logger.info(
                    "[TeamManager] stream task was cancelled during grace timeout: "
                    "session_id=%s",
                    session_id,
                )
                return True
            raise
        except Exception as exc:
            logger.warning(
                "[TeamManager] stream task exited with error during grace timeout: "
                "session_id=%s error=%s",
                session_id,
                exc,
            )
            return True

    async def terminate_session_runtime(self, session_id: str, reason: str = "") -> bool:
        """Stop-like teardown for the current team session runtime.

        This stops the foreground stream/monitor owned by claw and then asks the
        Runner-owned team runtime to enter the stop state. Used for explicit
        team stop so the same session can resume later.
        """
        async with self._get_lifecycle_lock(session_id):
            has_stream_task = session_id in self._stream_tasks
            has_local_team_runtime = self._has_local_team_runtime(session_id)
            has_team_runtime = (
                has_local_team_runtime
                or session_id in self._team_monitors
                or self.is_runtime_active(session_id)
                or self.is_runtime_pending(session_id)
            )
            if not has_stream_task and not has_team_runtime:
                return False
            logger.info(
                "[TeamManager] %s terminate team session runtime: session_id=%s",
                reason,
                session_id,
            )

            # Resolve team_name early before cleanup, from active/pending/metadata
            team_name = self._resolve_session_team_name(session_id)

            await kv_cache_hooks.dispatch_signal(
                "offload",
                session_id=session_id,
                team_name=team_name,
                reason=f"{reason}team-terminate",
            )

            # Stop Runner-owned runtime first before cleaning locals
            # to avoid gate/teardown races
            if team_name:
                await self._stop_runner_team_runtime(session_id, team_name, "terminate")

            if has_local_team_runtime:
                cleaned = await self._destroy_team(session_id)
            else:
                cleaned = False

            await self._finalize_runtime_cleanup(session_id, "terminate")
        logger.info(
            "[TeamManager] %steam session terminated: session_id=%s cleaned=%s",
            reason,
            session_id,
            cleaned,
        )
        return True

    async def cancel_session_runtime(self, session_id: str, reason: str = "") -> bool:
        """Cancel the current team session runtime, removing it from Runner pool.

        Unlike pause/terminate, this fully stops the Runner-owned team runtime
        so it is removed from the pool. This prevents subsequent sessions from
        hitting "present in pool but missing from DB" reject_inconsistent errors.

        Used for team cancel intent where the session should not be resumed.

        全程标记"拆除在途"（覆盖全部路径含异常）：清理可达数十秒，期间到达
        的 follow-up 请求靠该状态识别清理窗口并等待收尾（见 team_helpers 的
        follow-up 归一化），不得把新消息注入垂死旧回合。
        """
        self._begin_cancel_in_flight(session_id)
        cancel_t0 = time.perf_counter()
        try:
            return await self._cancel_session_runtime_impl(session_id, reason)
        finally:
            logger.info(
                "[TeamManager] lifecycle_timing cancel cancel_total duration_ms=%.0f",
                (time.perf_counter() - cancel_t0) * 1000,
            )
            # 兜底清除 cancel_requested：impl 异常退出也要解除对 pause 的
            # 抑制，否则后续 pause 会被永久抢占
            self._cancel_requested.pop(session_id, None)
            self._end_cancel_in_flight(session_id)

    async def _cancel_session_runtime_impl(self, session_id: str, reason: str = "") -> bool:
        """cancel_session_runtime 的实现体（"拆除在途"跟踪由外层 wrapper 负责）。"""
        logger.info(
            "[TeamManager] cancel_session_runtime 入口: session_id=%s reason=%s",
            session_id, reason,
        )
        # 世代校验（方案 epoch）：在入口（一切慢 await 之前）捕获当前世代，
        # 后续破坏性步骤前逐一复核——期间若有新回合注册（世代已递增），
        # 说明本次 cancel 迟到，必须放弃拆除以免误杀新回合。
        target_epoch = self.get_session_runtime_epoch(session_id)
        # 通知正在执行的 pause 操作中止自身，让 cancel 尽快获取 lifecycle lock
        self._cancel_requested[session_id] = True

        # 抢占：主动取消正在执行的 pause 任务，使其抛出 CancelledError 释放锁
        pause_task = self._active_pause_tasks.get(session_id)
        if pause_task and not pause_task.done():
            pause_task.cancel()
            logger.info(
                "[TeamManager] cancel: preempting pause task, session_id=%s",
                session_id,
            )

        team_agent = await self._resolve_live_team_agent(session_id)
        card = getattr(team_agent, "card", None)
        from jiuwenswarm.server.runtime.session.permission_interrupt_cancel import (
            prompt_language_from_team_agent,
        )

        language = prompt_language_from_team_agent(team_agent)
        settle_t0 = time.perf_counter() if team_agent is not None else None
        await self._settle_live_cancelled_permission_interrupt(
            session_id,
            team_agent,
            language=language,
        )
        # Skip the no-agent instant path; HITL settle can be slow when live.
        if settle_t0 is not None:
            logger.info(
                "[TeamManager] lifecycle_timing cancel permission_settle duration_ms=%.0f",
                (time.perf_counter() - settle_t0) * 1000,
            )

        # 世代校验点 1：上面的 settle 是慢 await（Runner 清理可达数十秒），
        # 期间新回合可能已注册。世代变了 → 本次 cancel 迟到：放弃一切拆除，
        # 不写终态记录（否则新回合的 waiter 会把正常退出误报为取消），
        # 也不清理新回合的 checkpoint 断点（那属于新回合的审批状态）。
        if not self._is_current_runtime_epoch(session_id, target_epoch):
            self._cancel_requested.pop(session_id, None)
            logger.info(
                "[TeamManager] %slate cancel superseded by newer round: session_id=%s",
                reason,
                session_id,
            )
            return False

        # 如果 lifecycle lock 被其他操作（如 pause）持有，先尝试直接停止 Runner
        # 以避免 cancel 被 pause 阻塞长达数分钟
        lock = self._get_lifecycle_lock(session_id)
        if lock.locked():
            team_name = self._resolve_session_team_name(session_id)
            if team_name:
                await self._dispatch_swarmflow_controller(session_id, action="stop")
                stop_t0 = time.perf_counter()
                await self._stop_runner_team_runtime(
                    session_id, team_name, "cancel: forced"
                )
                logger.info(
                    "[TeamManager] lifecycle_timing cancel stop_runner duration_ms=%.0f",
                    (time.perf_counter() - stop_t0) * 1000,
                )


        cancelled = False
        cleaned = False
        runner_stopped = False
        async with self._get_lifecycle_lock(session_id):
            # 清理 cancel_requested 标志
            self._cancel_requested.pop(session_id, None)

            # 世代校验点 2：等锁期间新回合仍可能注册（register_stream_task
            # 是同步方法，不拿本锁）。迟到 → 放弃拆除且不写终态记录。
            if not self._is_current_runtime_epoch(session_id, target_epoch):
                logger.info(
                    "[TeamManager] %slate cancel superseded by newer round "
                    "(inside lifecycle lock): session_id=%s",
                    reason,
                    session_id,
                )
                return False

            has_stream_task = session_id in self._stream_tasks
            has_local_team_runtime = self._has_local_team_runtime(session_id)
            has_team_runtime = (
                has_local_team_runtime
                or session_id in self._team_monitors
                or self.is_runtime_active(session_id)
                or self.is_runtime_pending(session_id)
            )
            has_swarmflow = self.has_swarmflow_runs(session_id)
            if has_stream_task or has_team_runtime or has_swarmflow:
                cancelled = True
                # 记录终态原因：stream task 被拆除后，follow-up waiter 靠它区分
                # "被取消退出"与"正常完成"，不再假报 is_complete
                # （_cancel_requested 在本函数内即被 pop，活不到 waiter 查询时刻）
                previous_terminal_state = self.get_session_terminal_state(session_id)
                self.record_session_terminal_state(session_id, "cancelled")
                logger.info(
                    "[TeamManager] %s cancel team session runtime: session_id=%s",
                    reason,
                    session_id,
                )

                # Resolve team_name early before cleanup, from active/pending/metadata
                team_name = self._resolve_session_team_name(session_id)

                # Drive the swarmflow controller BEFORE Runner.stop. Runner.stop
                # tears down the leader harness; without a controller-driven stop
                # the swarmflow coroutine dies as a plain cancel (no seal).
                await self._dispatch_swarmflow_controller(session_id, action="stop")

                # Stop Runner-owned runtime first before cancelling stream task
                # to avoid gate/teardown races and ensure pool removal
                if team_name:
                    stop_t0 = time.perf_counter()
                    try:
                        runner_stopped = await self._stop_runner_team_runtime(
                            session_id, team_name, "cancel"
                        )
                    except Exception:
                        # Failed teardown must not leave a terminal marker on a live round.
                        # A replacement round owns its own terminal state.
                        if self._is_current_runtime_epoch(session_id, target_epoch):
                            if previous_terminal_state is None:
                                self.clear_session_terminal_state(session_id)
                            else:
                                self.record_session_terminal_state(session_id, previous_terminal_state)
                        raise
                    logger.info(
                        "[TeamManager] lifecycle_timing cancel stop_runner duration_ms=%.0f",
                        (time.perf_counter() - stop_t0) * 1000,
                    )
                    if not self._is_current_runtime_epoch(session_id, target_epoch):
                        return False
                    await self._stop_runner_team_agent_transport(session_id)

                if not self._is_current_runtime_epoch(session_id, target_epoch):
                    return False
                await self._finalize_runtime_cleanup(session_id, "cancel")

        # HITL 后 runtime 可能已 IDLE：仍要清 checkpoint 里的权限断点，
        # 否则下一句纯文本仍可能撞上残留审批。返回值仍表示是否停到了 runtime。
        if self._is_current_runtime_epoch(session_id, target_epoch):
            await self._settle_persisted_cancelled_permission_interrupt(
                session_id,
                card=card,
                language=language,
            )
        if cancelled:
            logger.info(
                "[TeamManager] %steam session cancelled: session_id=%s cleaned=%s runner_stopped=%s",
                reason,
                session_id,
                cleaned,
                runner_stopped,
            )
        return cancelled

    async def stop_session_runtime(
        self,
        session_id: str,
        reason: str = "",
        *,
        stop_runner: bool = True,
    ) -> bool:
        """Stop local runtime resources and, by default, the Runner runtime.

        Permanent delete callers leave the Runner runtime alive until
        ``Runner.delete_agent_team(force=True)`` so agent-core can snapshot its
        member bindings before performing the equivalent stop itself.
        """
        async with self._get_lifecycle_lock(session_id):
            has_stream_task = session_id in self._stream_tasks
            has_local_team_runtime = self._has_local_team_runtime(session_id)
            has_team_runtime = (
                has_local_team_runtime
                or session_id in self._runner_team_agents
                or session_id in self._team_monitors
                or self.is_runtime_active(session_id)
                or self.is_runtime_pending(session_id)
            )
            if (
                not has_stream_task
                and not has_team_runtime
                and not self.has_swarmflow_runs(session_id)
            ):
                return False

            logger.info(
                "[TeamManager] %s stop team session runtime: session_id=%s",
                reason,
                session_id,
            )
            # Drive the swarmflow controller BEFORE the teardown below drops
            # it: without a controller-driven stop the run dies as a plain
            # cancel — no abort reason, no seal record (same ordering
            # rationale as the cancel path).
            await self._dispatch_swarmflow_controller(session_id, action="stop")
            team_agent = self._team_agents.pop(session_id, None) if has_local_team_runtime else None
            await self._cleanup_runtime_locals(session_id)

            stopped = False
            if has_local_team_runtime and team_agent is not None:
                stopped = await self._stop_local_team_runtime(session_id, team_agent)

            team_name = self._resolve_session_team_name(session_id)

            if team_name and stop_runner:
                try:
                    runner_stopped = await Runner.stop_agent_team(team_name=team_name, session_id=session_id)
                    stopped = runner_stopped or stopped
                except Exception as exc:
                    logger.warning(
                        "[TeamManager] runner stop failed: session_id=%s team_name=%s error=%s",
                        session_id,
                        team_name,
                        exc,
                    )
            if not has_local_team_runtime:
                try:
                    team_agent = self._runner_team_agents.get(session_id)
                    await release_a2x_reservations_for_session(session_id, team_agent=team_agent)
                except Exception as exc:
                    logger.warning(
                        "[TeamManager] release A2X reservations failed: session_id=%s error=%s",
                        session_id,
                        exc,
                    )
                if stop_runner:
                    await self._stop_runner_team_agent_transport(session_id)
                else:
                    # Runner.delete_agent_team(force=True) still owns the
                    # actual TeamAgent stop; drop only Jiuwenswarm's mirror.
                    self._runner_team_agents.pop(session_id, None)

            self.clear_active_runtime(session_id)
            self.clear_pending_runtime(session_id)

        logger.info(
            "[TeamManager] %steam session stopped: session_id=%s stopped=%s",
            reason,
            session_id,
            stopped,
        )
        return True

    async def pause_session_runtime(self, session_id: str, reason: str = "") -> bool:
        """Pause the current team runtime for this session.

        Team runtimes are persistent. The current implementation pauses by
        tearing down the foreground stream task and parking the Runner-owned
        runtime in paused state so a later `chat.send` can resume it.
        """
        # 世代校验（方案 epoch）：入口捕获当前世代，拆除前复核——
        # 慢 await 期间新回合已注册则本次 pause 迟到，放弃拆除。
        target_epoch = self.get_session_runtime_epoch(session_id)
        async with self._get_lifecycle_lock(session_id):
            has_stream_task = session_id in self._stream_tasks
            has_local_team_runtime = self._has_local_team_runtime(session_id)
            has_team_runtime = (
                has_local_team_runtime
                or session_id in self._team_monitors
                or self.is_runtime_active(session_id)
                or self.is_runtime_pending(session_id)
            )
            if not has_stream_task and not has_team_runtime:
                return False

            # 如果 cancel 请求已到达，中止 pause 并让 cancel 执行
            if self._cancel_requested.get(session_id):
                logger.info(
                    "[TeamManager] %s pause aborted: cancel requested for session_id=%s",
                    reason, session_id,
                )
                return False

            # 世代校验：等锁期间新回合可能已注册（register_stream_task
            # 是同步方法，不拿本锁）。迟到 → 放弃拆除，不写终态记录，
            # 否则新回合的 waiter 会把正常退出误报为暂停。
            if not self._is_current_runtime_epoch(session_id, target_epoch):
                logger.info(
                    "[TeamManager] %slate pause superseded by newer round: session_id=%s",
                    reason,
                    session_id,
                )
                return False

            logger.info(
                "[TeamManager] %s pause team session runtime: session_id=%s",
                reason,
                session_id,
            )
            # 记录终态原因：pause 同样会拆除当前流任务（interface 随后调
            # cancel_session_task），follow-up waiter 靠它如实上报"已暂停"而非假报完成
            previous_terminal_state = self.get_session_terminal_state(session_id)
            self.record_session_terminal_state(session_id, "paused")

            team_name = self._resolve_session_team_name(session_id)
            runner_paused = False
            if team_name:
                try:
                    # 再次检查 cancel 标志，避免在等待 Runner.pause 时 cancel 已到达
                    if self._cancel_requested.get(session_id):
                        logger.info(
                            "[TeamManager] %s pause aborted before Runner.pause: session_id=%s",
                            reason, session_id,
                        )
                        return False

                    # Park swarmflow runs BEFORE Runner.pause. Runner.pause tears
                    # down the leader harness, whose async-tool runtime cancels
                    # the swarmflow coroutine as a plain cancel — no abort reason,
                    # no pause record, and run_background's finally deregisters
                    # the handle. Pausing first lets the controller unwind the
                    # engine so it writes the pause record while the workflow
                    # handler is still alive, and parks the relaunch ticket.
                    await self._pause_swarmflow_runs(session_id)

                    # 注册当前 pause 任务，供 cancel 抢占取消
                    self._active_pause_tasks[session_id] = asyncio.current_task()
                    try:
                        runner_paused = await Runner.pause_agent_team(
                            team_name=team_name,
                            session_id=session_id,
                        )
                    except asyncio.CancelledError:
                        logger.info(
                            "[TeamManager] %s pause aborted: cancelled by cancel request, session_id=%s",
                            reason, session_id,
                        )
                        # 世代校验：被 cancel 抢占时的让路拆除也可能迟到——
                        # 若 Runner.pause 等待期间新回合已注册，这里的
                        # stop/cleanup 会误杀新回合，改为放弃（cancel 自身
                        # 会在校验中同步放弃）。
                        if not self._is_current_runtime_epoch(session_id, target_epoch):
                            logger.info(
                                "[TeamManager] %slate pause abort superseded by "
                                "newer round: session_id=%s",
                                reason,
                                session_id,
                            )
                            return False
                        team_name = self._resolve_session_team_name(session_id)
                        if team_name:
                            try:
                                await self._stop_runner_team_runtime(
                                    session_id, team_name, "pause aborted"
                                )
                            except Exception:
                                # A failed preemption must retain the still-stopping runtime.
                                if self._is_current_runtime_epoch(session_id, target_epoch):
                                    if previous_terminal_state is None:
                                        self.clear_session_terminal_state(session_id)
                                    else:
                                        self.record_session_terminal_state(session_id, previous_terminal_state)
                                return False
                        await self._finalize_runtime_cleanup(session_id, "pause aborted")
                        return False
                    finally:
                        self._active_pause_tasks.pop(session_id, None)

                except Exception as exc:
                    logger.warning(
                        "[TeamManager] runner pause failed: session_id=%s team_name=%s error=%s",
                        session_id,
                        team_name,
                        exc,
                    )

            if runner_paused:
                await self._wait_for_stream_task_exit(session_id)

            # Pause parks the runtime in place (resumable via a later chat.send),
            # so running workflows may still continue — do NOT finalize them.
            await self._cleanup_runtime_locals(session_id, finalize_workflows=False)
            self.clear_active_runtime(session_id)
            self.clear_pending_runtime(session_id)

        logger.info(
            "[TeamManager] %steam session paused: session_id=%s runner_paused=%s",
            reason,
            session_id,
            runner_paused,
        )
        return True

    async def delete_session_runtime(
        self,
        session_id: str,
        reason: str = "",
        *,
        sessions_root: str | Path | None = None,
    ) -> bool:
        """Delete a team-mode session and its session-scoped team data.

        Jiuwenswarm scopes team names by session id, so deleting a
        team-mode session should delete the corresponding Agent Team
        before the caller removes the local session directory. If the
        team name cannot be resolved from session metadata, fall back to
        releasing only the session checkpoint.
        """
        team_name = self._resolve_delete_session_team_name(
            session_id,
            sessions_root=sessions_root,
        )
        await kv_cache_hooks.stop_runtime_before_terminal_delete(
            self.stop_session_runtime,
            session_id=session_id,
            reason=reason,
        )
        from jiuwenswarm.server.runtime.runtime_resource_lifecycle import (
            release_runtime_resources_for_session,
        )

        await release_runtime_resources_for_session(
            session_id,
            reason="team_session_delete",
            sessions_root=sessions_root,
        )

        try:
            if team_name:
                deleted = await Runner.delete_agent_team(
                    team_name=team_name,
                    session_ids=[session_id],
                    force=True,
                )
                if not deleted:
                    logger.warning(
                        "[TeamManager] runner did not delete team session runtime: "
                        "session_id=%s team_name=%s",
                        session_id,
                        team_name,
                    )
                    return False
            else:
                logger.warning(
                    "[TeamManager] delete session runtime fell back to session release: "
                    "session_id=%s reason=missing_team_name",
                    session_id,
                )
                await Runner.release(session_id)
            logger.info(
                "[TeamManager] %steam session deleted: session_id=%s team_name=%s",
                reason,
                session_id,
                team_name,
            )
            return True
        except Exception as exc:
            logger.warning(
                "[TeamManager] failed to delete team session runtime: session_id=%s team_name=%s error=%s",
                session_id,
                team_name,
                exc,
            )
            return False

    async def _cancel_stream_task(self, session_id: str, reason: str) -> None:
        """Cancel one stream task while serializing its lifecycle operations."""
        async with self._get_lifecycle_lock(session_id):
            task = self._stream_tasks.get(session_id)
            if task is None:
                return
            if not task.done():
                logger.info(
                    "[TeamManager] %s cancel stream task session_id=%s",
                    reason,
                    session_id,
                )
                task.cancel()
            if not task.done():
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.warning(
                        "[TeamManager] stream task await after cancel failed session_id=%s: %s",
                        session_id,
                        exc,
                    )
            if self._stream_tasks.get(session_id) is task:
                self._stream_tasks.pop(session_id, None)

    async def cancel_all_stream_tasks(self, reason: str = "") -> None:
        """Cancel Team stream tasks after AgentServer disconnects."""
        session_ids = list(self._stream_tasks)
        await asyncio.gather(
            *(self._cancel_stream_task(session_id, reason) for session_id in session_ids),
        )


# Singleton TeamManager: all channels share one instance. Team runtime state
# (_stream_tasks / _initialized_sessions / _active_team_names /
# _pending_waiters / _cron_team_completion / rails / watchers) is indexed by
# session_id and is per-session, never per-channel. Sharing the instance lets a
# bridged follow-up request (e.g. a /join member replying from feishu while the
# originating web stream is still
# alive) see the originating channel's runtime markers so it is correctly
# routed through interact() instead of being misidentified as a first request
# and colliding with the Runner team pool.
_team_manager: TeamManager | None = None


def peek_team_manager() -> TeamManager | None:
    """Read the existing manager without initializing team services."""
    return _team_manager


def get_team_manager(channel_id: str | None = None) -> TeamManager:
    """Return the singleton TeamManager instance (channel_id is ignored)."""
    global _team_manager
    if _team_manager is None:
        _team_manager = TeamManager()
    return _team_manager


def find_team_skill_rail_across_managers(request_id: str) -> Any | None:
    """Find the TeamSkillEvolutionRail that owns a pending request."""
    return get_team_manager().find_team_skill_rail_for_request(request_id)


async def reload_team_skill_views_across_managers(session_id: str | None = None) -> int:
    """Reload Skill views on every (or one) channel TeamManager.

    Args:
        session_id: Optional session filter; ``None`` reloads all tracked sessions
            on the default channel manager.

    Returns:
        Total number of Skill rails reloaded.
    """
    tm = get_team_manager()
    return await tm.reload_team_skill_views(session_id)


async def cancel_all_team_stream_tasks_across_managers(reason: str = "") -> None:
    """Cancel all team stream tasks on the singleton manager."""
    await get_team_manager().cancel_all_stream_tasks(reason=reason)


async def stop_team_session_runtime_across_managers(
    session_id: str,
    reason: str = "",
    *,
    stop_runner: bool = True,
) -> bool:
    """Stop a team session runtime on the singleton manager."""
    return await get_team_manager().stop_session_runtime(
        session_id,
        reason=reason,
        stop_runner=stop_runner,
    )


def get_all_team_managers() -> list[TeamManager]:
    """Return the singleton manager wrapped in a list (callers iterate this)."""
    return [get_team_manager()]


def reset_team_manager(channel_id: str | None = None) -> None:
    """Reset the singleton TeamManager (channel_id is ignored)."""
    global _team_manager
    _team_manager = None
