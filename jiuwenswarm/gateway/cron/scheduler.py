from __future__ import annotations

import asyncio
import heapq
import json
import logging
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable
from zoneinfo import ZoneInfo

from jiuwenswarm.gateway.routing.agent_client import AgentServerClient
from jiuwenswarm.gateway.routing.session_index import is_remote_storage
from jiuwenswarm.gateway.cron.calc import (
    cron_next_push_dt as _cron_next_push_dt,
    cron_prev_push_dt,
    is_croniter_no_next_date,
)
from jiuwenswarm.gateway.cron.dingtalk_routing import (
    is_usable_dingtalk_staff_id,
    resolve_dingtalk_push_metadata,
)
from jiuwenswarm.gateway.cron.models import (
    CRON_JOB_DEFAULT_MODE,
    CronJob,
    CronRunState,
    CronTargetChannel,
    is_team_cron_mode,
    resolve_cron_job_timeout_seconds,
)
from jiuwenswarm.gateway.cron.store_base import CronJobStoreBackend
from jiuwenswarm.gateway.message_handler.message_handler import MessageHandler
from jiuwenswarm.common.e2a.gateway_normalize import e2a_from_agent_fields
from jiuwenswarm.common.schema.message import EventType, Message, ReqMethod
from jiuwenswarm.common.work_mode import DEFAULT_WEB_WORK_MODE

if TYPE_CHECKING:
    from jiuwenswarm.gateway.storage.protocols.ephemeral import EphemeralStore
from jiuwenswarm.server.runtime.session.session_history import append_history_record
from jiuwenswarm.server.runtime.session.session_metadata import _auto_title

logger = logging.getLogger(__name__)

# run-trace：定位 session.create 与 chat.send 之间断点（phase 见 _log_cron_run_phase）
_CRON_RUN_TRACE_PREFIX = "[Cron][run-trace]"

# 调度器自己消费 Agent 流时，这些帧要进正在看的 cron_* 窗口。
# chat.final：live 阶段也要先推一帧，让前端在 processing=false 拆线前用终稿
# 覆盖字级 delta 拼接；_on_push 仍会再推一次（前端去重/同文覆盖）。
_CRON_LIVE_FORWARD_EVENTS = frozenset({
    "chat.reasoning",
    "chat.delta",
    "chat.tool_call",
    "chat.tool_update",
    "chat.tool_result",
    "chat.processing_status",
    "chat.ask_user_question",
    # Token/cost 行依赖此帧；不转发则 live 气泡无 usage，刷新 history 才出现。
    "chat.usage_summary",
})
_CRON_LIVE_MIRROR_EVENTS = _CRON_LIVE_FORWARD_EVENTS | frozenset({"chat.final"})
_CRON_QUIET_PUSH_EVENTS = frozenset({
    EventType.CHAT_DELTA,
    EventType.CHAT_REASONING,
    EventType.CHAT_PROCESSING_STATUS,
})


def _log_cron_run_phase(
    phase: str,
    *,
    run_id: str = "",
    job_id: str = "",
    exec_session_id: str = "",
    **extra: Any,
) -> None:
    """结构化 Cron 单次执行轨迹日志，便于 grep run_id / exec_session_id。"""
    parts = [f"phase={phase}", f"host={socket.gethostname()}"]
    if job_id:
        parts.append(f"job_id={job_id}")
    if run_id:
        parts.append(f"run_id={run_id}")
    if exec_session_id:
        parts.append(f"exec_session_id={exec_session_id}")
    for key, value in extra.items():
        if value is not None and value != "":
            parts.append(f"{key}={value}")
    logger.info("%s %s", _CRON_RUN_TRACE_PREFIX, " ".join(parts))


def _now_utc_ts() -> float:
    return time.time()


def _file_item_needs_materialize(item: dict[str, Any]) -> bool:
    """产物项是否为待转换的 OBS 形态：URL 字段含 http(s) 且未带下载 token。

    URL 字段口径与 run_store.normalize_artifacts / materialize_outbound_files
    一致（download_url 优先，其次 url/uri）；已是网关代理链接
    （/file-api/download?url=…）不以 http 开头，自然落入 keep 侧。
    """
    raw = str(
        item.get("download_url") or item.get("url") or item.get("uri") or ""
    ).strip()
    token = str(item.get("download_token") or "").strip()
    return bool(raw.startswith(("http://", "https://")) and not token)


def _resolve_cron_execution_context(
    job: CronJob,
    *,
    ts: str,
    message_handler: MessageHandler | None = None,
) -> tuple[str, str]:
    """Resolve channel_id and session_id for team cron agent execution.

    Team jobs always use an isolated ``cron_*`` session so scheduled runs start
    fresh and are not cancelled when the creator TUI/web window closes
    (``cancel_agent_sessions_on_disconnect``). ``job.session_id`` is kept for IM
    push routing only.
    """
    _ = message_handler
    channel_id = (job.targets or CronTargetChannel.TUI.value).strip() or CronTargetChannel.TUI.value
    return channel_id, f"cron_{ts}_{job.id}"


def _normalize_workflow_result_text(result: str) -> str:
    text = result.strip()
    prefix = "Workflow completed, result:"
    if not text.startswith(prefix):
        return text
    remainder = text[len(prefix):].strip()
    try:
        parsed = json.loads(remainder)
    except json.JSONDecodeError:
        return remainder
    if not isinstance(parsed, dict):
        return remainder
    for key in ("final_report", "executive_summary", "summary", "report"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return remainder


def _persist_remote_cron_session_catalog(
    job: CronJob,
    session_id: str,
    *,
    now_ts: float,
) -> None:
    """remote 模式下把 cron 执行会话写入 Web 历史库 ``sessions`` 行。

    个人版 / local 磁盘模式不写，避免污染无 PG 的部署。失败只告警，
    不打断 Agent 执行（与 web ``session.create`` 落行失败不阻塞一致）。
    """
    sid = str(session_id or "").strip()
    if not sid or not is_remote_storage():
        return
    try:
        from jiuwenswarm.channels.web.history_store.api import ensure_session_row_sync

        title = _auto_title(str(job.description or job.name or "").strip())
        ensure_session_row_sync(
            sid,
            None,
            user=str(getattr(job, "user_id", None) or "").strip() or "guest",
            group_id=str(getattr(job, "group_id", None) or "").strip() or None,
            bot_id=str(getattr(job, "bot_id", None) or "").strip() or None,
            project_id=str(job.project_id or "").strip() or None,
            cron_id=str(job.id or "").strip() or None,
            work_mode=(
                str(getattr(job, "work_mode", None) or DEFAULT_WEB_WORK_MODE).strip()
                or None
            ),
            title=title or None,
            ts=float(now_ts),
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[Cron] persist exec session catalog failed job=%s session_id=%s",
            getattr(job, "id", ""),
            sid,
            exc_info=True,
        )


def _touch_remote_cron_session_catalog(session_id: str, *, now_ts: float) -> None:
    """remote 模式下刷新 cron 执行会话的活动时间，供侧栏按最近执行排序。"""
    sid = str(session_id or "").strip()
    if not sid or not is_remote_storage():
        return
    try:
        from jiuwenswarm.channels.web.history_store.api import touch_session_sync

        touch_session_sync(sid, None, ts=float(now_ts))
    except Exception:  # noqa: BLE001
        logger.warning(
            "[Cron] touch exec session catalog failed session_id=%s",
            sid,
            exc_info=True,
        )


async def _persist_remote_cron_history(job: CronJob, state: CronRunState) -> None:
    """Save the execution body independently of Pod-local files and push delivery.

    ``awaiting_approval`` has no assistant body yet, but the user/task prompt must
    still land in PG so refresh can restore the cron_* window content.
    """
    if not is_remote_storage() or not state.exec_session_id:
        return
    awaiting = state.status == "awaiting_approval"
    if not awaiting and not state.result_text:
        return
    try:
        from jiuwenswarm.channels.web.history_store.api import get_default_store

        store = get_default_store()
        request_id = f"cron-{state.run_id}"
        query = str(job.description or job.name or "").strip()
        if query:
            await store.record_user(
                request_id=request_id,
                session_id=state.exec_session_id,
                query=query,
                ts=state.started_at or state.finished_at,
                user=str(job.user_id or "").strip() or "guest",
                group_id=job.group_id,
                bot_id=job.bot_id,
                project_id=job.project_id,
                cron_id=job.id,
                work_mode=job.work_mode or DEFAULT_WEB_WORK_MODE,
            )
        if awaiting:
            return
        await store.record_assistant(
            request_id=request_id,
            session_id=state.exec_session_id,
            content=state.result_text,
            event_type="chat.final" if state.status == "succeeded" else "chat.error",
            ts=state.finished_at,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[Cron] persist exec history failed job=%s session_id=%s",
            job.id,
            state.exec_session_id,
            exc_info=True,
        )


def _extract_workflow_result_text(payload: dict | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    if str(payload.get("event_type") or "").strip() != "workflow.updated":
        return None
    workflow = payload.get("workflow")
    if not isinstance(workflow, dict):
        return None
    status = str(workflow.get("status") or "").strip().lower()
    if status not in ("completed", "failed"):
        return None

    summary = workflow.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()

    result = workflow.get("result")
    if isinstance(result, str) and result.strip():
        return _normalize_workflow_result_text(result)

    phases = workflow.get("phases")
    if isinstance(phases, list):
        for phase in reversed(phases):
            if not isinstance(phase, dict):
                continue
            agents = phase.get("agents")
            if not isinstance(agents, list):
                continue
            for agent in reversed(agents):
                if not isinstance(agent, dict):
                    continue
                outcome = agent.get("outcome")
                if isinstance(outcome, str) and outcome.strip():
                    return outcome.strip()

    if status == "failed":
        error = workflow.get("error")
        if error is not None:
            return f"[cron] SwarmFlow 执行失败: {error}"
    return None


def _extract_text_from_stream_payload(payload: dict | None) -> str | None:
    if not isinstance(payload, dict):
        return None
    event_type = str(payload.get("event_type") or "").strip()
    if event_type == "chat.final":
        content = payload.get("content")
        if isinstance(content, str) and content.strip():
            return content
    if event_type == "chat.error":
        error = payload.get("error")
        if isinstance(error, str) and error.strip():
            return error
    workflow_text = _extract_workflow_result_text(payload)
    if workflow_text:
        return workflow_text
    content = payload.get("content")
    if isinstance(content, str) and content.strip():
        return content
    return None


from jiuwenswarm.common.cron_team_completion import (
    apply_cron_team_round_event,
    cron_team_round_should_end,
    is_cron_leader_placeholder_text as _is_cron_leader_placeholder_text,
    new_cron_team_round_state,
)


def _is_cron_team_result_insufficient(*, text: str) -> bool:
    normalized = str(text or "").strip()
    if not normalized:
        return True
    return _is_cron_leader_placeholder_text(normalized)


def _pick_cron_team_result_text(*, leader_text: str, workflow_text: str) -> str:
    leader = str(leader_text or "").strip()
    workflow = str(workflow_text or "").strip()
    if leader and not _is_cron_leader_placeholder_text(leader):
        return leader
    if workflow:
        return workflow
    return leader


def _resolve_cron_team_timeout_result(
    *,
    leader_text: str,
    workflow_text: str,
    workflow_completed: bool,
    timeout_min: int,
) -> tuple[str, bool]:
    result_text = _pick_cron_team_result_text(
        leader_text=leader_text,
        workflow_text=workflow_text,
    )
    if result_text and workflow_completed and not _is_cron_leader_placeholder_text(result_text):
        return result_text, True
    if result_text and not _is_cron_leader_placeholder_text(result_text):
        return (
            f"{result_text}\n\n[cron] 任务流超时（>{timeout_min}min），以上为已获取的结果。",
            False,
        )
    return f"[cron] 任务执行超时（>{timeout_min}min）", False


def _extract_text_from_agent_payload(payload: dict | None) -> str:
    if not isinstance(payload, dict):
        return ""
    # AgentServer unary error responses use ok=False, payload={"error": "..."}
    # Pass through raw error text, same as normal chat behavior
    error = payload.get("error")
    if isinstance(error, str) and error.strip():
        return error
    # Common: {"content": {"output": "...", "result_type": "answer"}}
    content = payload.get("content")
    if isinstance(content, dict):
        out = content.get("output")
        if isinstance(out, str):
            return out
        if out is not None:
            return str(out)
        return str(content)
    if isinstance(content, str):
        return content
    # Fallbacks
    heartbeat = payload.get("heartbeat")
    if isinstance(heartbeat, str) and heartbeat:
        return heartbeat
    text = payload.get("text")
    if isinstance(text, str) and text:
        return text
    return ""


def _format_cron_broadcast_text(*, job_name: str, text: str, is_placeholder: bool) -> str:
    # Result body, in-progress placeholders, and [cron] status text are all
    # delivered as-is — no job-name prefix is prepended.
    return str(text or "").strip()


@dataclass(frozen=True, order=True)
class _Event:
    at_ts: float
    seq: int
    kind: str  # wake|push|push_update
    job_id: str
    run_id: str


class CronSchedulerService:
    """Async scheduler that wakes agent and pushes results to channels."""

    def __init__(
        self,
        *,
        store: CronJobStoreBackend,
        agent_client: AgentServerClient,
        message_handler: MessageHandler,
        now_fn: Callable[[], float] = _now_utc_ts,
        service_id: str = "default",
        agent_id: str = "default",
        run_ephemeral: "EphemeralStore | None" = None,
    ) -> None:
        self._store = store
        self._agent_client = agent_client
        self._message_handler = message_handler
        self._now_fn = now_fn
        self._service_id = str(service_id or "default").strip() or "default"
        self._agent_id = str(agent_id or "default").strip() or "default"
        self._run_ephemeral = run_ephemeral

        self._running = False
        self._task: asyncio.Task | None = None
        self._reload_event = asyncio.Event()

        self._jobs: dict[str, CronJob] = {}
        self._events: list[tuple[float, int, _Event]] = []
        self._seq = 0
        self._runs: dict[str, CronRunState] = {}  # run_id -> state
        self._run_tasks: dict[str, asyncio.Task] = {}
        self._last_store_revision: int = 0
        self._store_poll_interval: float = 5.0  # seconds
        # 企业库调度：wake 认领成功的 run_id，push 仅认认领副本处理
        self._claimed_run_ids: set[str] = set()
        # active-standby 下由 LeaderElection 控制：STANDBY 期间 loop 自旋但不消费事件
        self._active: bool = True
        # job_id -> (deadline_ts, exec_session_id)。审批卡未回复时跳过下一次触发。
        # 多副本时另写 Redis（见 _hold_job_for_permission）；读失败偏安全（当仍 hold）。
        self._permission_hold: dict[str, tuple[float, str]] = {}
        # 任务被取消时 finally 不能再 await 释放，改后台任务，避免拖垮收尾。
        self._runtime_release_tasks: set[asyncio.Task] = set()
        # 审批续跑终态回写为 fire-and-forget：asyncio 仅弱引用任务，
        # 不持强引用可能被 GC 提前回收，导致该行永久停在待审批态。
        self._notify_resumed_tasks: set[asyncio.Task] = set()
        # 取消路径的终态回写同理走后台任务：强引用防 GC。
        self._background_record_tasks: set[asyncio.Task] = set()

    @staticmethod
    def _redis_hold_required() -> bool:
        """distributed / active-standby 下 hold 必须以 Redis 为准；不可用则 fail-closed。"""
        try:
            from jiuwenswarm.extensions.redis.redis_runtime import get_declared_deployment_mode

            mode = str(get_declared_deployment_mode() or "").strip().lower()
            return mode in {"distributed", "active-standby"}
        except Exception:  # noqa: BLE001
            return False

    def _get_active_permission_hold(self, job_id: str) -> tuple[float, str] | None:
        item = self._permission_hold.get(job_id)
        if item is None:
            return None
        until, session_id = item
        if self._now_fn() >= until:
            self._permission_hold.pop(job_id, None)
            return None
        return until, str(session_id or "").strip()

    def _permission_hold_active(self, job_id: str) -> bool:
        return self._get_active_permission_hold(job_id) is not None

    def _permission_hold_session(self, job_id: str) -> str:
        held = self._get_active_permission_hold(job_id)
        return held[1] if held is not None else ""

    async def _permission_hold_session_async(self, job_id: str) -> tuple[str, str]:
        """返回 ``(session_id, source)``。

        ``source`` ∈ ``{'', 'local', 'redis', '__hold_unknown__'}``。
        Local hold first; then Redis. Redis required+unusable → sentinel
        ``__hold_unknown__``（sid 与 source 同为该哨兵）。
        """
        local = self._permission_hold_session(job_id)
        if local:
            return local, "local"
        if not self._redis_hold_required():
            return "", ""
        try:
            from jiuwenswarm.extensions.redis.redis_keys import cron_permission_hold_rel
            from jiuwenswarm.extensions.redis.redis_runtime import (
                get_gateway_redis_client_if_open,
            )

            client = get_gateway_redis_client_if_open()
            if client is None:
                logger.warning(
                    "[Cron] permission hold redis unavailable (fail-closed) job=%s",
                    job_id,
                )
                return "__hold_unknown__", "__hold_unknown__"
            raw = await client.get(cron_permission_hold_rel(job_id))
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] permission hold redis read failed (fail-closed) job=%s",
                job_id,
                exc_info=True,
            )
            return "__hold_unknown__", "__hold_unknown__"
        if raw is None:
            return "", ""
        if isinstance(raw, (bytes, bytearray)):
            text = bytes(raw).decode("utf-8", errors="replace").strip()
        else:
            text = str(raw or "").strip()
        if not text:
            return "", ""
        return text, "redis"

    async def _permission_hold_blocks_new_run(self, job_id: str) -> bool:
        """Whether wake / new run_now must not start a fresh execution."""
        sid, source = await self._permission_hold_session_async(job_id)
        if not sid:
            return False
        if sid == "__hold_unknown__":
            return True
        # 本机孤儿判定只适用于 local hold。Redis hold 可能是别的副本写入的，
        # 本机 _runs 看不到 awaiting_approval 时不得误清全局 hold（靠 TTL 回收）。
        if source == "local" and self._is_orphan_permission_hold(job_id, sid):
            self._clear_permission_hold_for_job(
                job_id, session_id=sid, reason="wake_orphan_hold",
            )
            return False
        return True

    def _find_awaiting_approval_run_id(self, job_id: str, session_id: str = "") -> str:
        sid = str(session_id or "").strip()
        for run_id, state in self._runs.items():
            if state.job_id != job_id or state.status != "awaiting_approval":
                continue
            if sid and str(state.exec_session_id or "").strip() != sid:
                continue
            return run_id
        return f"{job_id}:awaiting_approval"

    def _is_orphan_permission_hold(self, job_id: str, held_session_id: str) -> bool:
        """Hold 仍在，但已无真实 awaiting_approval / running 执行可续跑。

        典型：续跑 UI 已完成，但 Redis/本地 hold 未清；``run_now`` 只能复用旧
        会话（合成 ``job_id:awaiting_approval``），表现为卡住。真 HITL 时本机
        必有 ``awaiting_approval`` run，不得当孤儿清掉。
        """
        sid = str(held_session_id or "").strip()
        jid = str(job_id or "").strip()
        if not jid or not sid:
            return False
        for state in self._runs.values():
            if str(getattr(state, "job_id", "") or "").strip() != jid:
                continue
            status = str(getattr(state, "status", "") or "")
            exec_sid = str(getattr(state, "exec_session_id", "") or "").strip()
            if status == "awaiting_approval" and (not sid or exec_sid == sid):
                return False
            if exec_sid == sid and status == "running":
                return False
        return True

    def _clear_permission_hold_for_job(
        self, job_id: str, *, session_id: str = "", reason: str = "",
    ) -> None:
        jid = str(job_id or "").strip()
        if not jid:
            return
        self._permission_hold.pop(jid, None)
        self._schedule_hold_redis_clear(jid, session_id=session_id)
        sid = str(session_id or "").strip()
        if sid:
            try:
                from jiuwenswarm.gateway.cron.live_bus import cron_live_bus

                cron_live_bus.clear_session(sid)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[Cron] clear live after hold clear failed session=%s",
                    sid,
                    exc_info=True,
                )
        if reason:
            logger.info(
                "[Cron] cleared permission hold job=%s session=%s reason=%s",
                jid, sid or "-", reason,
            )

    def _hold_job_for_permission(self, job: CronJob, exec_session_id: str) -> None:
        timeout = float(resolve_cron_job_timeout_seconds(job))
        sid = str(exec_session_id or "")
        self._permission_hold[job.id] = (self._now_fn() + timeout, sid)
        self._schedule_hold_redis_write(job.id, sid, int(max(1, timeout)))

    def _schedule_hold_redis_write(self, job_id: str, session_id: str, ttl: int) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._redis_write_permission_hold(job_id, session_id, ttl))

    async def _redis_write_permission_hold(
        self, job_id: str, session_id: str, ttl: int,
    ) -> None:
        if not self._redis_hold_required():
            return
        try:
            from jiuwenswarm.extensions.redis.redis_keys import (
                cron_permission_hold_by_session_rel,
                cron_permission_hold_rel,
            )
            from jiuwenswarm.extensions.redis.redis_runtime import (
                get_gateway_redis_client_if_open,
            )

            client = get_gateway_redis_client_if_open()
            if client is None:
                logger.warning(
                    "[Cron] permission hold redis write skipped (no client) job=%s",
                    job_id,
                )
                return
            await client.set(
                cron_permission_hold_rel(job_id),
                session_id,
                ttl_seconds=ttl,
            )
            if session_id:
                await client.set(
                    cron_permission_hold_by_session_rel(session_id),
                    job_id,
                    ttl_seconds=ttl,
                )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] permission hold redis write failed job=%s",
                job_id,
                exc_info=True,
            )

    def _schedule_hold_redis_clear(
        self, job_id: str, *, session_id: str = "",
    ) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(
            self._redis_clear_permission_hold(job_id, session_id=session_id)
        )

    async def _redis_clear_permission_hold(
        self, job_id: str, *, session_id: str = "",
    ) -> None:
        if not self._redis_hold_required():
            return
        try:
            from jiuwenswarm.extensions.redis.redis_keys import (
                cron_permission_hold_by_session_rel,
                cron_permission_hold_rel,
            )
            from jiuwenswarm.extensions.redis.redis_runtime import (
                get_gateway_redis_client_if_open,
            )

            client = get_gateway_redis_client_if_open()
            if client is None:
                logger.warning(
                    "[Cron] permission hold redis clear skipped (no client) job=%s",
                    job_id,
                )
                return
            await client.delete(cron_permission_hold_rel(job_id))
            sid = str(session_id or "").strip()
            if sid:
                await client.delete(cron_permission_hold_by_session_rel(sid))
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] permission hold redis clear failed job=%s",
                job_id,
                exc_info=True,
            )

    def _schedule_hold_redis_clear_by_session(self, session_id: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self._redis_clear_permission_hold_by_session(session_id))

    async def _redis_clear_permission_hold_by_session(self, session_id: str) -> None:
        if not self._redis_hold_required():
            return
        sid = str(session_id or "").strip()
        if not sid:
            return
        try:
            from jiuwenswarm.extensions.redis.redis_keys import (
                cron_permission_hold_by_session_rel,
                cron_permission_hold_rel,
            )
            from jiuwenswarm.extensions.redis.redis_runtime import (
                get_gateway_redis_client_if_open,
            )

            client = get_gateway_redis_client_if_open()
            if client is None:
                return
            raw = await client.get(cron_permission_hold_by_session_rel(sid))
            if raw is None:
                return
            if isinstance(raw, (bytes, bytearray)):
                job_id = bytes(raw).decode("utf-8", errors="replace").strip()
            else:
                job_id = str(raw or "").strip()
            if job_id:
                await client.delete(cron_permission_hold_rel(job_id))
            await client.delete(cron_permission_hold_by_session_rel(sid))
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] permission hold redis clear-by-session failed session=%s",
                sid,
                exc_info=True,
            )

    def release_permission_hold_for_session(self, session_id: str) -> None:
        """审批续跑成功后调用：放开调度，并清 live replay。"""
        sid = str(session_id or "").strip()
        if not sid:
            return
        released_jobs: list[str] = []
        for job_id, (_until, held_sid) in list(self._permission_hold.items()):
            if held_sid == sid:
                self._permission_hold.pop(job_id, None)
                released_jobs.append(job_id)
        for job_id in released_jobs:
            self._schedule_hold_redis_clear(job_id, session_id=sid)
        if not released_jobs:
            # Local miss：按 session 匹配任意 run 取 job_id，或走 session 反查键。
            for _run_id, state in list(self._runs.items()):
                if str(getattr(state, "exec_session_id", "") or "").strip() != sid:
                    continue
                self._schedule_hold_redis_clear(state.job_id, session_id=sid)
                released_jobs.append(state.job_id)
            if not released_jobs:
                self._schedule_hold_redis_clear_by_session(sid)
        if not released_jobs and not self._redis_hold_required():
            return
        # 审批续跑改走 chat.send SSE；调度器已停读。清掉含 ask_user 的 live
        # replay，避免 /live 重订时把已答过的权限卡再弹出来。
        try:
            from jiuwenswarm.gateway.cron.live_bus import cron_live_bus

            cron_live_bus.clear_session(sid)
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] clear live replay after permission release failed session=%s",
                sid,
                exc_info=True,
            )

    def mark_permission_resume_succeeded(
        self,
        session_id: str,
        *,
        resume_summary: str | None = None,
        resume_file_items: list[dict] | None = None,
    ) -> None:
        """Resume ``chat.final`` arrived: leave awaiting_approval and release hold.

        续跑终稿正文/产物由流侧随收口传入：调度器在暂停后已停读 agent 流，
        ``state.result_text`` 停在暂停前，不回填会把旧行写成空摘要。"""
        sid = str(session_id or "").strip()
        if not sid:
            return
        summary = str(resume_summary or "").strip()
        files = list(resume_file_items or [])
        # 流侧产物为原始 chat.file 项：OBS url 形态须转成网关同源代理
        # 下载链接，与暂停前读流采集口径一致（读流侧同款分流）；否则
        # 同一产物在暂停前累计（代理链接）与续跑累加（内网 url）两侧
        # 形态不同，normalize_artifacts 去重键失效造成双计（检视
        # SF-12669-R6-001）。转换失败保留原始项兜底；白名单拒绝的项
        # 不保留原始外链（与出站路径一致）。
        if files:
            obs_items = [f for f in files if _file_item_needs_materialize(f)]
            keep_items = [f for f in files if not _file_item_needs_materialize(f)]
            if obs_items:
                try:
                    from jiuwenswarm.gateway.message_handler.outbound_file_materialize import (
                        materialize_outbound_files,
                    )

                    obs_items = materialize_outbound_files(obs_items)
                except Exception:  # noqa: BLE001
                    pass
            files = keep_items + obs_items
        for state in list(self._runs.values()):
            if str(getattr(state, "exec_session_id", "") or "").strip() != sid:
                continue
            if state.status == "awaiting_approval":
                state.status = "succeeded"
                state.finished_at = self._now_fn()
                if summary:
                    state.result_text = summary
                if files:
                    state.file_items = list(state.file_items or []) + files
                # 审批续跑完成：运行历史该行仍是暂停时刻的 awaiting_approval，
                # 这里补一次终态回写（best-effort，fire-and-forget，不阻塞释放）。
                resumed = state
                try:
                    task = asyncio.create_task(self._record_resumed_run_finished(resumed))
                    # 任务持强引用防 GC（asyncio 仅弱引用裸任务）。
                    self._notify_resumed_tasks.add(task)
                    task.add_done_callback(self._notify_resumed_tasks.discard)
                except RuntimeError:  # noqa: BLE001
                    pass
        # 内存态可能已不在（网关在暂停与答复之间重启过）：DB 侧兜底把该会话
        # 滞留的 awaiting_approval 行收口（fire-and-forget）。
        # 手上没有终稿时不抢跑：答复流的收口早于续跑真正的 chat.final 到达
        # （终稿多经 push 通道迟到），此刻收口会把行锁死在「无摘要的完成」，
        # 迟到的终稿反而修不进去——留给迟到终稿的收口补齐。
        if summary or files:
            try:
                settle_task = asyncio.create_task(
                    self._settle_stale_awaiting_runs(
                        sid, result_summary=summary, file_items=files
                    )
                )
                self._notify_resumed_tasks.add(settle_task)
                settle_task.add_done_callback(self._notify_resumed_tasks.discard)
            except RuntimeError:  # noqa: BLE001
                pass
        self.release_permission_hold_for_session(sid)

    async def _settle_stale_awaiting_runs(
        self,
        session_id: str,
        *,
        result_summary: str | None = None,
        file_items: list[dict] | None = None,
    ) -> None:
        """续跑收口兜底：DB 侧清理该会话滞留的待审批行。"""
        try:
            from jiuwenswarm.gateway.cron import run_store

            await run_store.settle_awaiting_runs_for_session(
                session_id,
                result_summary=result_summary,
                file_items=file_items,
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[CronRun] settle stale awaiting runs failed session=%s",
                session_id,
                exc_info=True,
            )

    async def _record_resumed_run_finished(self, state: CronRunState) -> None:
        """审批续跑后的终态回写：用续跑结果覆盖 awaiting_approval 行。"""
        if not self._use_db_schedule():
            return
        try:
            job = await self._store.get_job(state.job_id)
            if job is None:
                return
            await self._record_run_finished(job, state)
        except Exception:  # noqa: BLE001
            logger.warning(
                "[CronRun] record resumed finish failed job=%s run_id=%s",
                state.job_id,
                state.run_id,
                exc_info=True,
            )

    def _cancel_run_task(self, run_id: str, task: asyncio.Task, *, reason: str) -> None:
        """取消 in-flight run 并记录来源，便于关联 session.create 后未 chat.send。"""
        if task.done():
            return
        state = self._runs.get(run_id)
        job_id = state.job_id if state is not None else ""
        exec_session_id = (state.exec_session_id or "") if state is not None else ""
        _log_cron_run_phase(
            "run_task_cancel",
            run_id=run_id,
            job_id=job_id,
            exec_session_id=exec_session_id,
            reason=reason,
            task_name=task.get_name(),
        )
        task.cancel()

    def _log_run_task_done(self, run_id: str, task: asyncio.Task) -> None:
        """run agent 协程结束回调：区分正常完成、异常与外部 cancel。"""
        state = self._runs.get(run_id)
        job_id = state.job_id if state is not None else ""
        exec_session_id = (state.exec_session_id or "") if state is not None else ""
        if task.cancelled():
            _log_cron_run_phase(
                "run_task_done_cancelled",
                run_id=run_id,
                job_id=job_id,
                exec_session_id=exec_session_id,
                task_name=task.get_name(),
            )
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "%s phase=run_task_done_error job_id=%s run_id=%s exec_session_id=%s "
                "task_name=%s error=%s",
                _CRON_RUN_TRACE_PREFIX,
                job_id,
                run_id,
                exec_session_id,
                task.get_name(),
                exc,
                exc_info=exc,
            )
            return
        _log_cron_run_phase(
            "run_task_done_ok",
            run_id=run_id,
            job_id=job_id,
            exec_session_id=exec_session_id,
            task_name=task.get_name(),
        )

    def _run_ephemeral_field(self, run_id: str) -> str:
        from jiuwenswarm.gateway.storage.state.cron_run_codec import run_field_key

        return run_field_key(self._service_id, self._agent_id, run_id)

    async def _persist_run(self, state: CronRunState) -> None:
        if self._run_ephemeral is None:
            return
        from jiuwenswarm.gateway.storage.state.cron_run_codec import (
            RUNS_HASH,
            cron_run_to_bytes,
        )

        await self._run_ephemeral.hset(
            RUNS_HASH,
            self._run_ephemeral_field(state.run_id),
            cron_run_to_bytes(state),
        )

    async def _delete_run_ephemeral(self, run_id: str) -> None:
        if self._run_ephemeral is None:
            return
        from jiuwenswarm.gateway.storage.state.cron_run_codec import RUNS_HASH

        await self._run_ephemeral.hdel(RUNS_HASH, self._run_ephemeral_field(run_id))

    async def _clear_run_ephemeral(self) -> None:
        if self._run_ephemeral is None:
            return
        from jiuwenswarm.gateway.storage.state.cron_run_codec import (
            RUNS_HASH,
            run_field_key,
        )

        prefix = f"{self._service_id}:{self._agent_id}:"
        rows = await self._run_ephemeral.hgetall(RUNS_HASH)
        for field in rows:
            if str(field).startswith(prefix):
                await self._run_ephemeral.hdel(RUNS_HASH, field)

    async def _assign_run(self, run_id: str, state: CronRunState) -> None:
        self._runs[run_id] = state
        await self._persist_run(state)

    async def hydrate_runs_from_ephemeral(self) -> None:
        """启动时恢复本 tenant 的 run 快照（无 store 时 no-op）。"""
        if self._run_ephemeral is None:
            return
        from jiuwenswarm.gateway.storage.state.cron_run_codec import (
            RUNS_HASH,
            cron_run_from_bytes,
        )

        prefix = f"{self._service_id}:{self._agent_id}:"
        rows = await self._run_ephemeral.hgetall(RUNS_HASH)
        restored = 0
        for field, raw in rows.items():
            if not str(field).startswith(prefix):
                continue
            try:
                state = cron_run_from_bytes(raw)
            except Exception as exc:
                logger.warning("[Cron] skip corrupt run snapshot: %s", exc)
                continue
            self._runs[state.run_id] = state
            restored += 1
        if restored:
            logger.info(
                "[Cron] hydrated %d run snapshot(s) from ephemeral service_id=%s agent_id=%s",
                restored,
                self._service_id,
                self._agent_id,
            )

    async def _get_store_revision(self) -> int:
        try:
            return int(await self._store.get_revision())
        except Exception:
            return 0

    async def _sync_store_revision(self) -> None:
        """Snapshot current store revision to avoid redundant reloads."""
        self._last_store_revision = await self._get_store_revision()

    async def _check_store_changed(self) -> bool:
        """If store was modified or deleted externally, reload and return True."""
        rev = await self._get_store_revision()
        # Detect: modified (rev changed), deleted (rev 0 from nonzero), recreated (nonzero from 0).
        # Skip: no change, or both 0 (never had a file / Redis always 0).
        if rev != self._last_store_revision and (rev or self._last_store_revision):
            logger.info(
                "[Cron] store changed (revision %s -> %s), reloading",
                self._last_store_revision,
                rev,
            )
            await self.reload()
            return True
        return False

    def is_running(self) -> bool:
        return self._running

    def is_active(self) -> bool:
        return self._active

    def set_active(self, active: bool) -> None:
        """启用或暂停调度。失活时取消在飞行的 run 任务并清空事件，避免被旧事件唤醒后误触发；
        晋升为 PRIMARY 时由调用方在 ``set_active(True)`` 之前先 ``await reload()``，重新加载最新 jobs。
        """
        active = bool(active)
        if self._active == active:
            return
        self._active = active
        if active:
            logger.info("[Cron] scheduler activated (PRIMARY)")
        else:
            inflight = sum(1 for t in self._run_tasks.values() if not t.done())
            logger.info(
                "[Cron] scheduler deactivated (STANDBY); cancelling %d in-flight run(s), clearing events",
                inflight,
            )
            for rid, t in list(self._run_tasks.items()):
                if not t.done():
                    self._cancel_run_task(rid, t, reason="scheduler_deactivated_standby")
            self._run_tasks.clear()
            self._events.clear()
            self._runs.clear()
            if self._run_ephemeral is not None:
                try:
                    asyncio.get_running_loop().create_task(
                        self._clear_run_ephemeral(),
                        name="cron-clear-run-ephemeral",
                    )
                except RuntimeError:
                    pass
            self._seq = 0
            self._last_store_revision = 0
        # 无论激活/失活都唤醒一次 loop，让它立刻看到新状态
        self._reload_event.set()

    async def _cancel_agent_session(
        self,
        state: CronRunState,
        *,
        reason: str = "ghost",
    ) -> None:
        """Fire-and-forget: 向 AgentServer 发送 CHAT_CANCEL 中断请求。

        触发场景:
        - ``reason="ghost"``: cron_jobs.json 被删除或 job 被移除后，gateway
          的 asyncio Task 被 task.cancel() 取消，但这只终止了 gateway 端
          等待响应的协程。AgentServer 不知道请求已被取消，会继续执行 LLM
          调用。此方法主动发送中断请求，让后端也停止处理，彻底消灭"幽灵任务"。
        - ``reason="timeout"``: unary 超时分支（_run_unary_cron_job）在
          ``asyncio.wait_for`` 超时后仅取消了 gateway 端等待协程，若不
          主动 cancel，AgentServer 端的 task 会继续跑到完成——飞书等渠道
          会先收到"超时"文案，但任务实际仍在后台正常完成，结果到达 gateway
          时已无人接收而被丢弃（用户反馈"超时但结果正常完成"的矛盾现象）。
        - ``reason="error"``: agent 流处理抛出非超时异常时，同样停掉
          AgentServer 上还在跑的那一轮；日志原因与超时分开。

        session_id 必须用真实执行会话 ``state.exec_session_id``（格式
        ``cron_{ts}_{job.id}``）。AgentServer 的 ``_stop_session_interrupt_work``
        按 ``request.session_id`` 定位 in-flight task；若用旧占位
        ``cron_{job_id}`` 与真实会话不匹配，cancel 请求落不到点上。
        """
        target_session_id = (state.exec_session_id or "").strip() or f"cron_{state.job_id}"
        job = self._jobs.get(state.job_id)
        try:
            interrupt_env = e2a_from_agent_fields(
                request_id=f"cron-cancel-{state.run_id}",
                channel_id="__cron__",
                session_id=target_session_id,
                req_method=ReqMethod.CHAT_CANCEL,
                params={"cron": {"job_id": state.job_id, "run_id": state.run_id}},
                is_stream=False,
                timestamp=self._now_fn(),
                user_id=str(getattr(job, "user_id", "") or "").strip() or None,
            )
            await self._agent_client.send_request(interrupt_env)
            logger.info(
                "[Cron] AgentServer interrupt sent (%s): "
                "job_id=%s run_id=%s session_id=%s",
                reason,
                state.job_id,
                state.run_id,
                target_session_id,
            )
        except (OSError, RuntimeError) as exc:
            # Fire-and-forget: 网络断开、连接超时或 AgentServer 不可达
            # 都不影响主流程，只是最佳努力的中断
            logger.warning(
                "[Cron] AgentServer interrupt failed (%s, non-critical): "
                "job_id=%s run_id=%s session_id=%s error=%s",
                reason,
                state.job_id,
                state.run_id,
                target_session_id,
                exc,
            )

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self.reload()
        self._task = asyncio.create_task(self._loop(), name="cron-scheduler")
        logger.info("[Cron] scheduler started")

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        # best-effort cancel in-flight runs
        for rid, t in list(self._run_tasks.items()):
            if not t.done():
                self._cancel_run_task(rid, t, reason="scheduler_stop")
        self._run_tasks.clear()
        logger.info("[Cron] scheduler stopped")

    def _is_unfinished_manual_run(self, run_id: str, existing_job_ids: set[str]) -> bool:
        """Whether a run_now run still needs its one-shot wake/push events."""
        state = self._runs.get(run_id)
        return (
            state is not None
            and state.manual_trigger
            and state.job_id in existing_job_ids
            and state.status in ("pending", "running", "awaiting_approval")
        )

    async def reload(self) -> None:
        """Reload jobs from store and rebuild the event queue.

        When the store is empty (e.g. cron_jobs.json was deleted externally),
        all in-memory running tasks for jobs that no longer exist in the store
        are cancelled and their state cleaned up, preventing "ghost" tasks that
        continue executing and pushing results despite having no persistent record.
        """
        jobs = await self._store.list_jobs()
        all_job_ids = {j.id for j in jobs}
        # 本地内存仅保留运行中（启用且未过期）任务，用于事件队列构建；
        # 过期/已暂停任务仍留在 store 中供前端列表查询。
        running_jobs = [
            j for j in jobs
            if bool(j.enabled) and not bool(getattr(j, "expired", False))
        ]
        self._jobs = {j.id: j for j in running_jobs}
        new_job_ids = all_job_ids

        # 保留飞行中的 push_update 事件，但仅限于仍存在于 store 中的 job。
        # 不存在的 job 的 push_update 不应继续推送：store 已无记录意味着
        # 用户已明确删除了这些任务（或删除了整个文件），它们的运行结果
        # 也应该中止，否则会形成"幽灵任务"——/cron 显示无任务但后台仍在推送。
        pending_push_updates = [
            (at_ts, seq, ev)
            for at_ts, seq, ev in self._events
            if ev.kind == "push_update" and ev.job_id in new_job_ids
        ]
        # 手动 run-now 的 wake/push 是一次性事件：run_id 取自触发时刻而不是
        # cron 表达式，reload 无法按表达式重排它们。若在消费前被清空，该 run
        # 会永远停在 pending（首轮执行不开始），外部只能等超时（#5586）。
        # 未完成且所属 job 仍在 store 中的手动 run 事件与 push_update 一并保留。
        pending_manual_events = [
            (at_ts, seq, ev)
            for at_ts, seq, ev in self._events
            if ev.kind in ("wake", "push") and self._is_unfinished_manual_run(ev.run_id, new_job_ids)
        ]
        self._events.clear()
        # 不重置 _seq：保留的 push_update 事件携带原始 seq 值，
        # 若重置为 0，新调度事件的 seq 会从 1 开始递增，与保留事件的 seq 碰撞。
        # 当 at_ts 也相同时，heapq 元组比较回退到 _Event 比较（即使 _Event
        # 已加 order=True，仍应避免 seq 碰撞以保证排序语义正确）。
        for item in pending_push_updates + pending_manual_events:
            heapq.heappush(self._events, item)

        # 取消并清理不再存在于 store 中的运行任务（ghost tasks）。
        # 这些 task 的 job 已经没有持久化记录了，继续运行只会产生
        # 无法被用户管理（无 job_id 可删除）的后台任务。
        # 同时向 AgentServer 发送 CHAT_CANCEL 中断请求，否则
        # task.cancel() 只取消 gateway 端的等待协程，AgentServer
        # 仍会继续执行 LLM 请求（用户看到的"后台还在派发"现象）。
        ghost_run_ids = [
            rid for rid, state in self._runs.items()
            if state.job_id not in new_job_ids
        ]
        for rid in ghost_run_ids:
            state = self._runs[rid]
            task = self._run_tasks.pop(rid, None)
            if task is not None and not task.done():
                logger.info(
                    "[Cron] cancelling ghost run task: job_id=%s run_id=%s "
                    "(job no longer in store)",
                    state.job_id,
                    rid,
                )
                self._cancel_run_task(rid, task, reason="ghost_job_removed_from_store")
                # 向 AgentServer 发送 fire-and-forget 中断请求，让后端真正停止 LLM 处理
                asyncio.create_task(
                    self._cancel_agent_session(state),
                    name=f"cron-ghost-cancel-{state.job_id}",
                )
            await self._delete_run_ephemeral(rid)
            self._runs.pop(rid, None)

        now = self._now_fn()
        use_db_schedule = self._use_db_schedule()
        for job in jobs:
            try:
                if use_db_schedule:
                    from jiuwenswarm.gateway.cron.db_schedule import (
                        ensure_job_next_run_at,
                        next_run_at_to_datetime,
                    )

                    push_dt = next_run_at_to_datetime(job)
                    if push_dt is None:
                        push_dt = await ensure_job_next_run_at(job)
                    if push_dt is None:
                        continue
                    if getattr(job, "mode", "") == "proactive.tick":
                        offset = 0
                    else:
                        offset = max(0, int(job.wake_offset_seconds or 0))
                    wake_dt = push_dt - timedelta(seconds=offset)
                    run_id = f"{job.id}:{int(push_dt.timestamp())}"
                else:
                    push_dt, wake_dt, run_id = self._compute_next_run(job, now_ts=now)
            except Exception as exc:  # noqa: BLE001
                if self._is_croniter_no_next_date(exc):
                    # 已过期的 one-shot：标记 expired 并停用，避免 UI 仍显示"运行中/已暂停"。
                    # 这里故意不提前 continue 掉 disabled 的任务——一个单次任务如果在到期前
                    # 被手动暂停，同样需要能被检测到"已经没有下一次执行时间"从而转入过期态，
                    # 否则会永远卡在"已暂停"（见 2026-07-16 bugfix）。
                    # proactive job 的 enabled 由 ConfigPanel 开关管，scheduler 不碰。
                    # 幂等保护：已经是 expired+disabled 状态的任务不再重复写回——
                    # store.update_job 每次都会刷 updated_at 和 cron_jobs.json 的 mtime，
                    # 若对已过期任务每次 reload 都写一次，会形成"mtime 变 → _check_store_changed
                    # 触发 reload → 又写一次 → mtime 又变"的循环（每 5 秒一轮），导致过期任务的
                    # updated_at 一直是最新的、永远排在任务列表最前面（PR #3756 review 期间
                    # 发现的 Bug7 回归）
                    is_proactive = getattr(job, "mode", "") == "proactive.tick"
                    already_expired = bool(getattr(job, "expired", False))
                    already_disabled = is_proactive or not bool(getattr(job, "enabled", True))
                    if not (already_expired and already_disabled):
                        try:
                            patch = {"expired": True}
                            if not is_proactive:
                                patch["enabled"] = False
                                job.enabled = False
                            job.expired = True
                            await self._store.update_job(job.id, patch)
                        except Exception as update_exc:  # noqa: BLE001
                            logger.warning(
                                "[Cron] mark expired failed job=%s: %s",
                                job.id,
                                update_exc,
                            )
                else:
                    logger.warning("[Cron] compute next run failed job=%s: %s", job.id, exc)
                continue
            if not job.enabled:
                continue
            # 幂等保护：reload 清空事件队列后重新排入，但同一 run_id
            # 可能已执行中或已完成（wake_offset 过大时 wake_dt 在过去，
            # 每次 reload 都会立刻触发）。跳过已活跃 run 的 wake 事件，
            # 但 push 事件仍需排入——_on_push 内部有 pushed_final 兜底。
            existing = self._runs.get(run_id)
            already_active = (
                existing is not None
                and existing.status in ("running", "succeeded", "failed", "awaiting_approval")
            ) or (
                run_id in self._run_tasks
                and not self._run_tasks[run_id].done()
            )
            # 崩溃恢复保护：gateway 重启后 _runs/_run_tasks 清空，already_active
            # 失效。若 wake_dt 已在过去（本应在崩溃前触发的 wake），重排 wake 会
            # 立即触发 _on_wake 创建新 agent task（新 session_id），而 AgentServer
            # 上原 task 可能还在跑 → 重复执行。此时跳过 wake 重排，宁可丢结果也
            # 不重复触发。push 事件也不排（崩溃后 _runs 无 state，_on_push 会重建
            # state 并推占位——但此时根本没有执行，推占位会误导用户）。
            # 仅当内存无该 run 记录时启用此保护（existing is None 即崩溃重启特征）。
            wake_already_passed = wake_dt.timestamp() <= now
            crash_recovery_skip = (
                not use_db_schedule
                and existing is None
                and wake_already_passed
            )
            if not already_active and not crash_recovery_skip:
                self._schedule_event(wake_dt, "wake", job.id, run_id)
            # push 事件：已 active 时仍需排入——_on_push 内部有 pushed_final 兜底，
            # 若 agent 还没完成到达 push 时间会推"正在执行中"占位，完成后 push_update
            # 仍可补发最终结果。崩溃恢复分支除外（无 state、无执行，推占位会误导）。
            if not crash_recovery_skip:
                self._schedule_event(push_dt, "push", job.id, run_id)
            if crash_recovery_skip:
                logger.info(
                    "[Cron] reload skip wake+push (crash recovery, wake_dt in past) "
                    "job=%s run_id=%s wake_dt=%s",
                    job.id, run_id, wake_dt.isoformat(),
                )

        await self._sync_store_revision()
        self._reload_event.set()

    async def trigger_run_now(self, job_id: str) -> str:
        info = await self.trigger_run_now_info(job_id)
        return str(info["run_id"])

    async def trigger_run_now_info(
        self, job_id: str, *, preallocate: bool = False
    ) -> dict[str, Any]:
        job_id = str(job_id or "").strip()
        # 上一轮工具审批未完成：立即执行复用旧 cron_*，勿再开空会话（否则前端转圈、Agent 不跑）。
        # hold 按 job_id 索引（本地 + Redis）；Redis 不可用时 fail-closed 拒绝新开跑。
        held_sid, hold_source = await self._permission_hold_session_async(job_id)
        if held_sid == "__hold_unknown__":
            raise RuntimeError(
                "cron permission hold state unavailable; refusing new run (fail-closed)"
            )
        if held_sid:
            # 仅本机 hold 可做孤儿清理；Redis hold 视为仍有效（多副本 fail-safe）。
            if hold_source == "local" and self._is_orphan_permission_hold(
                job_id, held_sid,
            ):
                # UI 已跑完但本机 hold 残留 → 清掉后走新建。
                # 真待审批时本机必有 awaiting_approval run，不会进此分支。
                self._clear_permission_hold_for_job(
                    job_id,
                    session_id=held_sid,
                    reason="run_now_orphan_hold",
                )
            else:
                held_run_id = self._find_awaiting_approval_run_id(job_id, held_sid)
                logger.info(
                    "[Cron] run_now reuses pending approval session job=%s "
                    "run_id=%s session_id=%s source=%s",
                    job_id,
                    held_run_id,
                    held_sid,
                    hold_source,
                )
                return {
                    "run_id": held_run_id,
                    "session_id": held_sid,
                    "awaiting_approval": True,
                    "reused_pending_session": True,
                }
        job = self._jobs.get(job_id) or await self._store.get_job(job_id)
        if job is None:
            raise KeyError("job not found")
        self._jobs[job.id] = job
        now = datetime.now(tz=ZoneInfo(job.timezone))
        push_dt = now
        wake_dt = now
        run_id = f"{job.id}:{int(push_dt.timestamp())}"
        channel_id, exec_session_id = self._make_execution_context(job)
        # 非 team 模式：web「立即执行」需要返回真实执行会话给前端跳转。
        # 否则前端跳到占位 ``cron_<ts>_<job.id>``，该会话从未真正 session.create，
        # 打开显示"没有可恢复的消息"，且不在 cron 轮询列表里，不会自动刷新。
        # 仅 web 路径（preallocate=True）提前创建真实会话，_on_wake 检测到
        # session_preallocated 后复用，避免重复创建。创建失败降级为占位 id，
        # run_now 仍会调度，执行时再兜底创建。
        session_preallocated = False
        if preallocate:
            mode = str(job.mode or CRON_JOB_DEFAULT_MODE).strip() or CRON_JOB_DEFAULT_MODE
            if not is_team_cron_mode(mode):
                try:
                    exec_project_dir = self._resolve_cron_project_dir(job)
                    exec_session_id = await self._allocate_single_agent_session(
                        job,
                        mode=mode,
                        project_dir=exec_project_dir,
                        run_id=run_id,
                    )
                    session_preallocated = True
                except Exception as prealloc_exc:  # noqa: BLE001
                    logger.warning(
                        "[Cron] run_now preallocate session failed job=%s run_id=%s: %s",
                        job.id, run_id, prealloc_exc,
                    )
        state = CronRunState(
            run_id=run_id,
            job_id=job.id,
            wake_at_iso=wake_dt.isoformat(),
            push_at_iso=push_dt.isoformat(),
            job_name=job.name,
            targets=job.targets,
            session_id=job.session_id,
            chat_type=job.chat_type,
            timezone=job.timezone,
            exec_channel_id=channel_id,
            exec_session_id=exec_session_id,
            manual_trigger=True,
            session_preallocated=session_preallocated,
        )
        await self._assign_run(run_id, state)
        self._schedule_event(wake_dt, "wake", job.id, run_id)
        self._schedule_event(push_dt, "push", job.id, run_id)
        self._reload_event.set()
        return {"run_id": run_id, "session_id": exec_session_id}

    def _make_execution_context(self, job: CronJob) -> tuple[str, str]:
        ts = format(int(time.time() * 1000), "x")
        mode = str(job.mode or CRON_JOB_DEFAULT_MODE).strip() or CRON_JOB_DEFAULT_MODE
        if is_team_cron_mode(mode):
            return _resolve_cron_execution_context(
                job,
                ts=ts,
                message_handler=self._message_handler,
            )
        return "__cron__", f"cron_{ts}_{job.id}"

    @staticmethod
    def _resolve_cron_project_dir(job: CronJob) -> str:
        """解析 job.project_id 对应的项目目录，供 session.create 归属。

        与 ``_on_wake`` 共享同一解析逻辑，避免 run_now 预分配会话与正常触发
        两处各写一份。解析失败返回空串（AgentServer 侧按默认目录兜底）。
        """
        try:
            from jiuwenswarm.server.runtime.session import project_store as _ps

            return _ps.get_project_dir_by_id(job.project_id) or ""
        except Exception as pdir_exc:  # noqa: BLE001
            logger.warning(
                "[Cron] resolve project_dir failed job=%s: %s", job.id, pdir_exc,
            )
            return ""

    async def _allocate_single_agent_session(
        self,
        job: CronJob,
        *,
        mode: str,
        project_dir: str,
        run_id: str,
    ) -> str:
        job_user_id = str(getattr(job, "user_id", None) or "").strip() or None
        _log_cron_run_phase(
            "session_create_begin",
            run_id=run_id,
            job_id=job.id,
            mode=mode,
            request_id=f"cron-session-create-{run_id}",
        )
        env = e2a_from_agent_fields(
            request_id=f"cron-session-create-{run_id}",
            channel_id="__cron__",
            req_method=ReqMethod.SESSION_CREATE,
            params={
                "create_token": f"cron:{run_id}",
                "mode": mode,
                "is_swarm": False,
                "project_id": job.project_id or "",
                "project_dir": project_dir,
                "work_mode": job.work_mode or DEFAULT_WEB_WORK_MODE,
                "model_name": job.model_name or None,
                "cron_id": job.id,
                "service_id": str(getattr(job, "service_id", None) or self._service_id),
                "agent_id": str(getattr(job, "agent_id", None) or self._agent_id),
                "group_id": str(getattr(job, "group_id", None) or "").strip(),
                "bot_id": str(getattr(job, "bot_id", None) or "").strip(),
                "user_id": job_user_id or "",
                "title": _auto_title(str(job.description or job.name or "").strip()),
            },
            is_stream=False,
            timestamp=self._now_fn(),
            user_id=job_user_id,
            metadata={
                "cron": {"job_id": job.id, "run_id": run_id},
                "service_id": str(getattr(job, "service_id", None) or self._service_id),
                "agent_id": str(getattr(job, "agent_id", None) or self._agent_id),
                "routing": {
                    "bot_id": str(getattr(job, "bot_id", None) or "").strip(),
                    "group_id": str(getattr(job, "group_id", None) or "").strip(),
                },
            },
        )
        response = await self._agent_client.send_request(env)
        payload = dict(response.payload or {}) if isinstance(response.payload, dict) else {}
        if not response.ok:
            _log_cron_run_phase(
                "session_create_failed",
                run_id=run_id,
                job_id=job.id,
                ok=False,
                error=str(payload.get("error") or "cron session.create failed"),
            )
            raise RuntimeError(str(payload.get("error") or "cron session.create failed"))
        session_id = str(
            payload.get("session_id") or payload.get("sessionId") or ""
        ).strip()
        if not session_id:
            _log_cron_run_phase(
                "session_create_empty_session_id",
                run_id=run_id,
                job_id=job.id,
            )
            raise RuntimeError("cron session.create returned empty session_id")
        _log_cron_run_phase(
            "session_create_ok",
            run_id=run_id,
            job_id=job.id,
            exec_session_id=session_id,
            ok=True,
        )
        await asyncio.to_thread(
            _persist_remote_cron_session_catalog,
            job,
            session_id,
            now_ts=self._now_fn(),
        )
        return session_id

    def _schedule_event(self, at_dt: datetime, kind: str, job_id: str, run_id: str) -> None:
        at_ts = float(at_dt.timestamp())
        self._seq += 1
        ev = _Event(at_ts=at_ts, seq=self._seq, kind=kind, job_id=job_id, run_id=run_id)
        heapq.heappush(self._events, (ev.at_ts, ev.seq, ev))
        # 若事件已在 1 秒内到期（如 push_update 补发），需唤醒主循环，否则会等到 timeout（可能 10 分钟）
        if at_ts <= self._now_fn() + 1.0:
            self._reload_event.set()

    _MISSED_TRIGGER_WINDOW_SECONDS = 10.0

    def _compute_next_run(self, job: CronJob, *, now_ts: float) -> tuple[datetime, datetime, str]:
        tz = ZoneInfo(job.timezone)
        base = datetime.fromtimestamp(now_ts, tz=tz)
        try:
            push_dt = _cron_next_push_dt(job.cron_expr, base)
        except Exception as original_exc:
            if not self._is_croniter_no_next_date(original_exc):
                raise original_exc
            prev_dt = cron_prev_push_dt(job.cron_expr, base)
            elapsed = (base.timestamp() - prev_dt.timestamp())
            if elapsed <= self._MISSED_TRIGGER_WINDOW_SECONDS:
                logger.info(
                    "[Cron] one-shot job=%s missed trigger by %.1fs (within %ss window), "
                    "scheduling immediate execution instead of marking expired",
                    job.id, elapsed, self._MISSED_TRIGGER_WINDOW_SECONDS,
                )
                push_dt = prev_dt
            else:
                raise original_exc
        # proactive.tick 无视 wake_offset——到点就执行，不提前 wake。
        # 否则 wake_dt = push_dt - offset 可能在过去，导致 reschedule 后立刻
        # 触发 → 每 6 秒循环（实测 14:26-14:28 反复 triggering 同一 run_id）。
        if getattr(job, "mode", "") == "proactive.tick":
            offset = 0
        else:
            offset = max(0, int(job.wake_offset_seconds or 0))
        wake_dt = push_dt - timedelta(seconds=offset)
        run_id = f"{job.id}:{int(push_dt.timestamp())}"
        return push_dt, wake_dt, run_id

    @staticmethod
    def _is_croniter_no_next_date(exc: Exception) -> bool:
        """croniter 找不到下一次日期（通常为单次 year 固定为过去）时视为过期。"""
        return is_croniter_no_next_date(exc)

    @staticmethod
    def _use_db_schedule() -> bool:
        from jiuwenswarm.gateway.cron.db_schedule import should_use_db_schedule

        return should_use_db_schedule()

    async def _claim_wake(self, job: CronJob, run_id: str) -> bool:
        if not self._use_db_schedule():
            self._claimed_run_ids.add(run_id)
            return True
        state = self._runs.get(run_id)
        if state is not None and state.manual_trigger:
            self._claimed_run_ids.add(run_id)
            logger.info(
                "[Cron] db schedule claim bypassed (manual run_now) job=%s run_id=%s",
                job.id,
                run_id,
            )
            return True
        from jiuwenswarm.gateway.cron.db_schedule import (
            claim_oneshot_run,
            claim_periodic_run,
            compute_next_push_after_fire,
            fire_at_from_run_id,
            is_oneshot_job,
        )

        fire_at = fire_at_from_run_id(run_id, job)
        if fire_at is None:
            logger.warning(
                "[Cron] db schedule claim skipped: no fire_at job=%s run_id=%s",
                job.id,
                run_id,
            )
            return False
        if is_oneshot_job(job):
            ok = await claim_oneshot_run(job, fire_at)
            if ok:
                self._claimed_run_ids.add(run_id)
                self._jobs.pop(job.id, None)
            else:
                logger.warning(
                    "[Cron] db schedule oneshot claim failed job=%s run_id=%s fire_at=%s",
                    job.id,
                    run_id,
                    fire_at.isoformat(),
                )
            return ok
        ok = await claim_periodic_run(job, fire_at)
        if ok:
            self._claimed_run_ids.add(run_id)
            next_push = compute_next_push_after_fire(job, fire_at)
            if next_push is not None:
                job.next_run_at = next_push.timestamp()
        else:
            logger.warning(
                "[Cron] db schedule periodic claim failed job=%s run_id=%s fire_at=%s "
                "db_next_run_at=%s",
                job.id,
                run_id,
                fire_at.isoformat(),
                getattr(job, "next_run_at", None),
            )
        return ok

    def _push_allowed(self, run_id: str) -> bool:
        if not self._use_db_schedule():
            return True
        return run_id in self._claimed_run_ids

    async def _loop(self) -> None:
        while self._running:
            try:
                if not self._active:
                    self._reload_event.clear()
                    try:
                        await asyncio.wait_for(
                            self._reload_event.wait(),
                            timeout=self._store_poll_interval,
                        )
                    except asyncio.TimeoutError:
                        pass
                    continue

                if not self._events:
                    self._reload_event.clear()
                    try:
                        await asyncio.wait_for(
                            self._reload_event.wait(),
                            timeout=self._store_poll_interval,
                        )
                    except asyncio.TimeoutError:
                        await self._check_store_changed()
                    continue

                now = self._now_fn()
                at_ts, _, ev = self._events[0]
                delay = max(0.0, at_ts - now)

                if delay > 0:
                    self._reload_event.clear()
                    try:
                        await asyncio.wait_for(
                            self._reload_event.wait(),
                            timeout=min(delay, self._store_poll_interval),
                        )
                        continue
                    except asyncio.TimeoutError:
                        # Check if store changed before processing the event
                        if await self._check_store_changed():
                            continue
                        # If delay hasn't elapsed yet, loop back to re-check
                        if self._now_fn() < at_ts:
                            continue

                # due
                heapq.heappop(self._events)
                await self._handle_event(ev)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Cron] scheduler loop error: %s", exc, exc_info=True)
                await asyncio.sleep(0.5)

    async def _handle_event(self, ev: _Event) -> None:
        job = self._jobs.get(ev.job_id)

        # Long-horizon stage: toast / inbox only — never fall through to ordinary
        # cron LLM wake (that creates stray cron_* sessions and stamps cron_id).
        if job is not None and ev.kind == "wake":
            try:
                from jiuwenswarm.gateway.long_horizon.job_tags import (
                    is_long_horizon_cron_job,
                    parse_long_horizon_description,
                    should_drop_oneshot_after_mark_due,
                )
            except Exception as exc:
                logger.warning(
                    "[Cron] long_horizon import failed job=%s: %s",
                    getattr(job, "id", ev.job_id),
                    exc,
                    exc_info=True,
                )
                is_lh = str(getattr(job, "id", "") or "").startswith("lh-")
                if is_lh:
                    return
            else:
                if is_long_horizon_cron_job(job):
                    logger.info(
                        "[Cron] long_horizon stage wake job=%s run_id=%s",
                        job.id,
                        ev.run_id,
                    )
                    try:
                        desc = str(getattr(job, "description", "") or "")
                        parsed = parse_long_horizon_description(desc)
                        if parsed is None:
                            logger.warning(
                                "[Cron] long_horizon job missing tags job=%s",
                                job.id,
                            )
                            return
                        task_id, stage_id = parsed
                        from jiuwenswarm.gateway.long_horizon.agent_call import (
                            broadcast_stage_due,
                            call_agent_long_horizon,
                        )

                        targets = str(getattr(job, "targets", "") or "web").strip() or "web"
                        result = await call_agent_long_horizon(
                            action="mark_due",
                            params={
                                "task_id": task_id,
                                "stage_id": stage_id,
                                "job_id": job.id,
                                "service_id": self._service_id,
                                "agent_id": self._agent_id,
                            },
                            channel_id=targets,
                            agent_client=self._agent_client,
                            service_id=self._service_id,
                            agent_id=self._agent_id,
                        )
                        if result.get("success"):
                            await broadcast_stage_due(
                                self._message_handler,
                                result,
                                channel_id=targets,
                            )
                        if job.delete_after_run:
                            if not should_drop_oneshot_after_mark_due(result):
                                logger.warning(
                                    "[Cron] long_horizon mark_due failed, keep job=%s err=%s",
                                    job.id,
                                    result.get("error"),
                                )
                            else:
                                try:
                                    await self._store.delete_job(job.id, force=True)
                                    self._jobs.pop(job.id, None)
                                except Exception as exc:
                                    logger.warning(
                                        "[Cron] delete long_horizon job failed "
                                        "job=%s: %s",
                                        job.id,
                                        exc,
                                    )
                                    try:
                                        await self._store.update_job(
                                            job.id, {"expired": True}
                                        )
                                        job.expired = True
                                    except Exception as mark_exc:
                                        logger.warning(
                                            "[Cron] mark long_horizon job expired failed "
                                            "job=%s: %s",
                                            job.id,
                                            mark_exc,
                                        )
                        logger.info(
                            "[Cron] long_horizon stage done job=%s success=%s",
                            job.id,
                            result.get("success"),
                        )
                    except Exception as exc:
                        logger.warning(
                            "[Cron] long_horizon stage wake failed job=%s: %s",
                            job.id,
                            exc,
                            exc_info=True,
                        )
                    return

        # Handle proactive.tick mode: send WebSocket request to AgentServer
        if job is not None and job.mode == "proactive.tick" and ev.kind == "wake":
            if not await self._claim_wake(job, ev.run_id):
                return
            logger.info("[Cron] triggering proactive.tick for job=%s run_id=%s", job.id, ev.run_id)
            try:
                # Create run state for tracking
                tz = ZoneInfo(job.timezone)
                push_ts = int(ev.run_id.split(":")[-1])
                push_dt = datetime.fromtimestamp(push_ts, tz=tz)
                wake_dt = push_dt - timedelta(seconds=max(0, int(job.wake_offset_seconds or 0)))
                state = CronRunState(
                    run_id=ev.run_id,
                    job_id=job.id,
                    wake_at_iso=wake_dt.isoformat(),
                    push_at_iso=push_dt.isoformat(),
                    job_name=job.name,
                    targets=job.targets,
                    session_id=job.session_id,
                    chat_type=job.chat_type,
                    timezone=job.timezone,
                )
                await self._assign_run(ev.run_id, state)
                state.status = "running"
                state.started_at = self._now_fn()

                # Send proactive.tick request to AgentServer via WebSocket
                envelope = e2a_from_agent_fields(
                    request_id=f"proactive-tick-{ev.run_id}",
                    channel_id="__cron__",
                    session_id=f"cron_{job.id}",
                    req_method=ReqMethod.PROACTIVE_TICK,
                    params={"target_channel": job.targets or None},
                    is_stream=False,
                    timestamp=self._now_fn(),
                    metadata={"cron": {"job_id": job.id, "run_id": ev.run_id}},
                    user_id=str(job.user_id or "").strip() or None,
                )
                resp = await self._agent_client.send_request(envelope)

                state.finished_at = self._now_fn()
                if resp.ok:
                    success = resp.payload.get("success", False) if resp.payload else False
                    state.status = "succeeded" if success else "skipped"
                    # success 现在表示"是否真的推送了推荐"(cooldown/无新内容/配额已满均为 False)。
                    # 文案与实际一致：不再出现"已发送"但实际没内容的情况。
                    state.result_text = "推荐已发送" if success else "本次无需推荐（冷却中或无新内容）"
                    logger.info("[Cron] proactive.tick completed job=%s success=%s", job.id, success)
                else:
                    state.status = "failed"
                    state.error = resp.payload.get("error", "unknown") if resp.payload else "unknown"
                    logger.warning("[Cron] proactive.tick failed job=%s: %s", job.id, state.error)
            except Exception as exc:
                logger.warning("[Cron] proactive.tick failed job=%s: %s", job.id, exc, exc_info=True)
            # proactive.tick 走专属分支提前 return，跳过下方通用 reschedule。
            if self._use_db_schedule():
                await self.reload()
                return
            try:
                push_dt, wake_dt, next_run_id = self._compute_next_run(job, now_ts=self._now_fn())
                if push_dt.timestamp() <= self._now_fn():
                    logger.info(
                        "[Cron] one-shot job=%s push_dt is in the past (%s), "
                        "marking expired instead of rescheduling",
                        job.id, push_dt.isoformat(),
                    )
                    job.expired = True
                    await self._store.update_job(job.id, {"expired": True})
                    return
                self._schedule_event(wake_dt, "wake", job.id, next_run_id)
                self._schedule_event(push_dt, "push", job.id, next_run_id)
            except Exception as exc:  # 兜底：reschedule 失败不阻断本次 tick 结果（下个 reload 会重排）
                if self._is_croniter_no_next_date(exc):
                    try:
                        is_proactive = getattr(job, "mode", "") == "proactive.tick"
                        patch = {"expired": True}
                        if not is_proactive:
                            patch["enabled"] = False
                            job.enabled = False
                        job.expired = True
                        await self._store.update_job(job.id, patch)
                    except Exception as update_exc:  # 兜底：标记过期失败仅告警，不影响主流程
                        logger.warning("[Cron] mark expired after proactive.tick failed job=%s: %s", job.id, update_exc)
                else:
                    logger.warning("[Cron] reschedule after proactive.tick failed job=%s: %s", job.id, exc)
            return

        if job is None and ev.kind != "push_update":
            return
        # For wake/push/push_update events: if the job no longer exists in the
        # persistent store (e.g. cron_jobs.json was deleted), skip execution.
        # This prevents "ghost tasks" — tasks that continue running and pushing
        # results even though the user sees no tasks in /cron and has no job_id
        # to manage or delete them.
        # Note: push_update was previously exempted to deliver already-computed
        # results, but that exemption creates the ghost task problem. When the
        # store is gone, the job is gone, and its results should not be pushed.
        store_job = await self._store.get_job(ev.job_id)
        if store_job is None:
            # If job was in memory but not in store, reload to clear stale data
            if ev.kind in ("wake", "push") and job is not None:
                logger.info(
                    "[Cron] job %s no longer in store (file may have been deleted), "
                    "skipping event %s and triggering reload",
                    ev.job_id, ev.kind,
                )
                await self.reload()
            elif ev.kind == "push_update":
                logger.info(
                    "[Cron] push_update skipped: job %s no longer in store "
                    "(file may have been deleted), skipping ghost push job_id=%s run_id=%s",
                    ev.job_id, ev.job_id, ev.run_id,
                )
            return
        if job is None and ev.kind == "push_update":
            # Job not in _jobs but still in store (e.g. disabled/expired job):
            # rebuild from state for routing purposes. This is legitimate —
            # push_update for a disabled one-shot job that's still in the store
            # must still deliver its result.
            state = self._runs.get(ev.run_id)
            if state is None:
                logger.info("[Cron] push_update skipped: no state and no job job_id=%s run_id=%s", ev.job_id, ev.run_id)
                return
            job = CronJob(
                id=state.job_id,
                name=state.job_name or "",
                enabled=False,
                expired=False,
                cron_expr="",
                timezone=state.timezone or "Asia/Shanghai",
                targets=state.targets or "",
                session_id=state.session_id,
                chat_type=state.chat_type,
            )
            logger.info("[Cron] push_update using rebuilt job from state job_id=%s run_id=%s", ev.job_id, ev.run_id)
        # push_update 是对已触发任务的补发，即使单次任务已过期也必须放行，否则真正结果永远发不出去
        if not job.enabled and ev.kind != "push_update":
            return

        if ev.kind == "wake":
            if not await self._claim_wake(job, ev.run_id):
                return
            await self._on_wake(job, ev.run_id)
        elif ev.kind == "push":
            if not self._push_allowed(ev.run_id):
                logger.debug(
                    "[Cron] push skipped: not claim owner job=%s run_id=%s",
                    job.id,
                    ev.run_id,
                )
                return
            await self._on_push(job, ev.run_id)
            if job.delete_after_run:
                # 不删除，改为标记过期（与自然过期的一次性任务行为一致）
                logger.info("[Cron] delete_after_run job=%s, marking expired after push", job.id)
                try:
                    is_proactive = getattr(job, "mode", "") == "proactive.tick"
                    patch = {"expired": True}
                    if not is_proactive:
                        patch["enabled"] = False
                        job.enabled = False
                    job.expired = True
                    await self._store.update_job(job.id, patch)
                except Exception as update_exc:
                    logger.warning("[Cron] mark expired after push failed job=%s: %s", job.id, update_exc)
                return
            # proactive.tick 的 wake 分支（525）已处理执行 + reschedule，push 事件
            # 在此仅 _on_push（已 return，不做推送）。若 push 也 reschedule，会和
            # wake 的 reschedule 重复排 wake 事件，形成 push→reschedule→wake→
            # reschedule→push 循环（实测每 6 秒反复 triggering 同一 run_id）。
            # proactive.tick 跳过 push 的 reschedule，由 wake 分支统一管调度。
            if getattr(job, "mode", "") == "proactive.tick":
                return
            if self._use_db_schedule():
                await self.reload()
                return
            try:
                push_dt, wake_dt, next_run_id = self._compute_next_run(job, now_ts=self._now_fn())
                if push_dt.timestamp() <= self._now_fn():
                    logger.info(
                        "[Cron] one-shot job=%s push_dt is in the past (%s), "
                        "marking expired instead of rescheduling",
                        job.id, push_dt.isoformat(),
                    )
                    job.enabled = False
                    job.expired = True
                    await self._store.update_job(job.id, {"enabled": False, "expired": True})
                    return
                self._schedule_event(wake_dt, "wake", job.id, next_run_id)
                self._schedule_event(push_dt, "push", job.id, next_run_id)
            except Exception as exc:  # noqa: BLE001
                if self._is_croniter_no_next_date(exc):
                    # 执行后无下一次：将任务标记为过期并停用。
                    try:
                        job.enabled = False
                        job.expired = True
                        await self._store.update_job(job.id, {"enabled": False, "expired": True})
                    except Exception as update_exc:  # noqa: BLE001
                        logger.warning(
                            "[Cron] mark expired after push failed job=%s: %s",
                            job.id,
                            update_exc,
                        )
                else:
                    logger.warning("[Cron] compute next run failed after push job=%s: %s", job.id, exc)
        elif ev.kind == "push_update":
            if not self._push_allowed(ev.run_id):
                logger.debug(
                    "[Cron] push_update skipped: not claim owner job=%s run_id=%s",
                    ev.job_id,
                    ev.run_id,
                )
                return
            await self._on_push_update(job, ev.run_id)

    async def _on_wake(self, job: CronJob, run_id: str) -> None:
        state = self._runs.get(run_id)
        if state is None:
            tz = ZoneInfo(job.timezone)
            # Approx from run_id timestamp suffix
            try:
                push_ts = int(run_id.split(":")[-1])
            except Exception:
                push_ts = int(self._now_fn())
            push_dt = datetime.fromtimestamp(push_ts, tz=tz)
            wake_dt = push_dt - timedelta(seconds=max(0, int(job.wake_offset_seconds or 0)))
            state = CronRunState(
                run_id=run_id,
                job_id=job.id,
                wake_at_iso=wake_dt.isoformat(),
                push_at_iso=push_dt.isoformat(),
                job_name=job.name,
                targets=job.targets,
                session_id=job.session_id,
                chat_type=job.chat_type,
                timezone=job.timezone,
            )
            await self._assign_run(run_id, state)

        # 幂等保护：reload 可能对同一 run_id 重复排入 wake 事件。
        # 如果该 run 已完成（succeeded/failed）或已有结果文本，不再重复执行 agent。
        if state.status in ("succeeded", "failed", "awaiting_approval"):
            logger.info(
                "[Cron] _on_wake skipped: already %s run_id=%s job=%s",
                state.status, run_id, job.id,
            )
            return
        if state.result_text and state.pushed_final:
            logger.info(
                "[Cron] _on_wake skipped: result already pushed run_id=%s job=%s",
                run_id, job.id,
            )
            return
        if run_id in self._run_tasks and not self._run_tasks[run_id].done():
            _log_cron_run_phase(
                "wake_skipped_run_inflight",
                run_id=run_id,
                job_id=job.id,
                task_name=self._run_tasks[run_id].get_name(),
            )
            return

        if await self._permission_hold_blocks_new_run(job.id):
            # 定时触发：跳过，避免未审批又开一轮。立即执行应在 trigger_run_now_info 已复用旧会话；
            # 若仍进到这里（竞态/旧事件），也只标 skipped，禁止假成功。
            # Redis 不可用时同样 skip（fail-closed，避免双跑）。
            state.status = "skipped"
            state.finished_at = self._now_fn()
            held_sid, hold_source = await self._permission_hold_session_async(job.id)
            logger.info(
                "[Cron] _on_wake skipped: permission card pending job=%s run_id=%s "
                "manual=%s held_session=%s source=%s",
                job.id,
                run_id,
                bool(state.manual_trigger),
                held_sid,
                hold_source,
            )
            return

        _log_cron_run_phase("wake_start_run_agent", run_id=run_id, job_id=job.id)

        async def _run_agent() -> None:
            state.status = "running"
            state.started_at = self._now_fn()
            await self._record_run_started(job, state)
            ok = False
            awaiting_permission = False
            mode = CRON_JOB_DEFAULT_MODE
            channel_id = ""
            exec_session_id = ""
            envelope = None
            _log_cron_run_phase(
                "run_agent_begin",
                run_id=run_id,
                job_id=job.id,
                task_name=asyncio.current_task().get_name() if asyncio.current_task() else "",
            )
            try:
                mode = str(job.mode or CRON_JOB_DEFAULT_MODE).strip() or CRON_JOB_DEFAULT_MODE
                if state.exec_channel_id and state.exec_session_id:
                    channel_id = state.exec_channel_id
                    exec_session_id = state.exec_session_id
                else:
                    channel_id, exec_session_id = self._make_execution_context(job)
                    state.exec_channel_id = channel_id
                    state.exec_session_id = exec_session_id
                # 解析 project_dir 供 AgentServer 写入会话归属（与 project_id 联动）
                exec_project_dir = self._resolve_cron_project_dir(job)
                if not is_team_cron_mode(mode):
                    if state.session_preallocated and state.exec_session_id:
                        # run_now 已提前创建真实会话，直接复用，避免重复 session.create。
                        exec_session_id = state.exec_session_id
                        # 二次 ensure：预分配落行失败时给一次补偿，成功则为幂等。
                        await asyncio.to_thread(
                            _persist_remote_cron_session_catalog,
                            job,
                            exec_session_id,
                            now_ts=self._now_fn(),
                        )
                        _log_cron_run_phase(
                            "run_agent_reuse_preallocated_session",
                            run_id=run_id,
                            job_id=job.id,
                            exec_session_id=exec_session_id,
                        )
                    else:
                        _log_cron_run_phase(
                            "run_agent_before_session_create",
                            run_id=run_id,
                            job_id=job.id,
                            mode=mode,
                        )
                        exec_session_id = await self._allocate_single_agent_session(
                            job,
                            mode=mode,
                            project_dir=exec_project_dir,
                            run_id=run_id,
                        )
                        state.exec_channel_id = "__cron__"
                        state.exec_session_id = exec_session_id
                        _log_cron_run_phase(
                            "run_agent_after_session_create",
                            run_id=run_id,
                            job_id=job.id,
                            exec_session_id=exec_session_id,
                        )
                else:
                    # team 不走 session.create 预分配，信封 session_id 即执行会话。
                    await asyncio.to_thread(
                        _persist_remote_cron_session_catalog,
                        job,
                        exec_session_id,
                        now_ts=self._now_fn(),
                    )
                # 开跑落行时会话可能尚未建立；此处会话已定，回填执行会话
                # ID，让进行中的运行行也能从历史页跳转（best-effort）。
                if self._use_db_schedule() and (state.exec_session_id or "").strip():
                    from jiuwenswarm.gateway.cron import run_store as _rs

                    await _rs.update_run_session(state.run_id, state.exec_session_id or "")
                cron_meta = {
                    "job_id": job.id,
                    "job_name": job.name,
                    "run_id": run_id,
                    "push_at": state.push_at_iso,
                    "wake_at": state.wake_at_iso,
                    "current_time": datetime.fromtimestamp(self._now_fn(), tz=ZoneInfo(job.timezone)).isoformat(),
                }
                params: dict[str, Any] = {
                    "content": job.description,
                    "query": job.description,
                    "mode": mode,
                    "cron": cron_meta,
                    "cron_id": job.id,
                    "project_id": job.project_id or "",
                    "project_dir": exec_project_dir,
                    "work_mode": job.work_mode or DEFAULT_WEB_WORK_MODE,
                    "service_id": self._service_id,
                    "agent_id": self._agent_id,
                }
                if job.model_name:
                    params["model_name"] = job.model_name
                if getattr(job, "group_id", None):
                    params["group_id"] = job.group_id
                if getattr(job, "bot_id", None):
                    params["bot_id"] = job.bot_id
                if getattr(job, "user_id", None):
                    params["user_id"] = job.user_id
                envelope = e2a_from_agent_fields(
                    request_id=f"cron-{run_id}",
                    channel_id=channel_id,
                    session_id=exec_session_id,
                    req_method=ReqMethod.CHAT_SEND,
                    params=params,
                    is_stream=is_team_cron_mode(mode),
                    timestamp=self._now_fn(),
                    user_id=str(getattr(job, "user_id", None) or "").strip() or None,
                    metadata={
                        "cron": {"job_id": job.id, "run_id": run_id},
                        # cron 无外部请求头，身份在此显式带上，链路追踪按用户归属。
                        "user_id": str(getattr(job, "user_id", None) or "").strip(),
                        "service_id": self._service_id,
                        "agent_id": self._agent_id,
                        "routing": {
                            "bot_id": str(getattr(job, "bot_id", None) or "").strip(),
                            "group_id": str(getattr(job, "group_id", None) or "").strip(),
                        },
                    },
                )
                _log_cron_run_phase(
                    "run_agent_chat_envelope_ready",
                    run_id=run_id,
                    job_id=job.id,
                    exec_session_id=exec_session_id,
                    request_id=f"cron-{run_id}",
                    channel_id=channel_id,
                    is_team=is_team_cron_mode(mode),
                    query_len=len(str(job.description or "")),
                )
                if is_team_cron_mode(mode):
                    timeout_seconds = resolve_cron_job_timeout_seconds(job)
                    text, ok = await self._run_team_stream_job(
                        envelope=envelope,
                        exec_session_id=exec_session_id,
                        cron_meta=cron_meta,
                        timeout_seconds=timeout_seconds,
                    )
                else:
                    envelope.is_stream = True
                    timeout_seconds = resolve_cron_job_timeout_seconds(job)
                    _log_cron_run_phase(
                        "run_agent_before_chat_send",
                        run_id=run_id,
                        job_id=job.id,
                        exec_session_id=exec_session_id,
                        timeout_seconds=timeout_seconds,
                    )
                    text, ok, awaiting_permission = await self._run_agent_stream_job(
                        envelope=envelope,
                        job=job,
                        state=state,
                        timeout_seconds=timeout_seconds,
                    )
                    _log_cron_run_phase(
                        "run_agent_after_chat_send",
                        run_id=run_id,
                        job_id=job.id,
                        exec_session_id=exec_session_id,
                        ok=ok,
                        result_text_len=len(text or ""),
                    )
                await self._mark_last_session_ready(job, exec_session_id)
                if awaiting_permission:
                    state.result_text = None
                    state.error = None
                    state.status = "awaiting_approval"
                    self._hold_job_for_permission(job, exec_session_id)
                    logger.info(
                        "[Cron] run paused for permission: job_id=%s exec_session_id=%s",
                        job.id, exec_session_id,
                    )
                else:
                    logger.info(
                        "[Cron] run finished: job_id=%s exec_session_id=%s "
                        "mode=%s ok=%s result_text_len=%d",
                        job.id, exec_session_id, mode, ok, len(text or ""),
                    )
                    state.result_text = text
                    state.status = "succeeded" if ok else "failed"
            except asyncio.CancelledError:
                state.status = "failed"
                state.error = "cancelled"
                _log_cron_run_phase(
                    "run_agent_cancelled",
                    run_id=run_id,
                    job_id=job.id,
                    exec_session_id=exec_session_id or state.exec_session_id or "",
                    envelope_built=envelope is not None,
                    had_result_text=bool(state.result_text),
                )
                # Ghost task: cancelled by reload because job no longer in store.
                # Do NOT schedule push_update — the user has removed this job and
                # should not see any result from it. Raising CancelledError here
                # so the finally block can detect it via state.error == "cancelled"
                # and skip push_update scheduling.
                raise
            except Exception as exc:  # noqa: BLE001
                state.status = "failed"
                state.error = str(exc)
                _log_cron_run_phase(
                    "run_agent_exception",
                    run_id=run_id,
                    job_id=job.id,
                    exec_session_id=exec_session_id or state.exec_session_id or "",
                    envelope_built=envelope is not None,
                    error=str(exc),
                )
                logger.exception(
                    "[Cron] run_agent failed job_id=%s run_id=%s exec_session_id=%s",
                    job.id,
                    run_id,
                    exec_session_id or state.exec_session_id or "",
                )
            finally:
                state.finished_at = self._now_fn()
                # 流已返回（含结束时的 touch）。非审批才释放槽位，且放在历史落库之前，
                # 缩短和用户续聊 route 叠在一起的窗口。等审批必须留着原槽位。
                if not awaiting_permission:
                    release_sid = exec_session_id or state.exec_session_id or ""
                    if state.error == "cancelled":
                        self._schedule_runtime_session_release(release_sid)
                    else:
                        await self._release_finished_exec_session(release_sid)
                # 运行历史：终态回写（状态/耗时/摘要/产物快照/工作空间目录），
                # best-effort，放在释放执行槽位之后——写库不阻塞续聊路由窗口。
                # 取消路径不 await（与同块 _schedule_runtime_session_release 的
                # 既有约定一致：CancelledError 再入会打断收尾，行会停在
                # running），改后台任务强引用执行。
                if state.error == "cancelled":
                    task = asyncio.create_task(self._record_run_finished(job, state))
                    self._background_record_tasks.add(task)
                    task.add_done_callback(self._background_record_tasks.discard)
                else:
                    await self._record_run_finished(job, state)
                is_cancelled_ghost = state.error == "cancelled"
                if not is_cancelled_ghost:
                    await asyncio.to_thread(
                        _touch_remote_cron_session_catalog,
                        exec_session_id or state.exec_session_id or "",
                        now_ts=state.finished_at,
                    )
                should_deliver_result = bool(state.result_text) and not is_cancelled_ghost
                # Ensure failed runs also produce result_text so push logic can deliver it.
                # But for cancelled ghost tasks, skip — no result should be pushed for
                # a job the user has removed.
                missing_result_text = not state.result_text
                should_fill_error_result = (
                    not awaiting_permission
                    and missing_result_text
                    and bool(state.error)
                )
                if should_fill_error_result and not is_cancelled_ghost:
                    state.result_text = f"[cron] 任务执行失败: {state.error}"
                if not is_cancelled_ghost:
                    await _persist_remote_cron_history(job, state)
                # local 模式保留磁盘兜底；remote 正文写历史库，避免依赖原 Pod。
                local_fallback_ok = not is_cancelled_ghost and not is_remote_storage()
                if state.result_text and not ok and local_fallback_ok:
                    query = ""
                    if envelope is not None and isinstance(envelope.params, dict):
                        query = str(
                            envelope.params.get("query")
                            or envelope.params.get("content")
                            or ""
                        ).strip()
                    if not query:
                        query = str(job.description or job.name or "").strip()
                    req_id = getattr(envelope, "request_id", "") if envelope else ""
                    ch = job.targets or channel_id
                    started = state.started_at or self._now_fn()
                    if query:
                        append_history_record(
                            session_id=exec_session_id,
                            request_id=req_id,
                            channel_id=ch,
                            role="user",
                            content=query,
                            timestamp=started,
                            mode=mode,
                        )
                    append_history_record(
                        session_id=exec_session_id,
                        request_id=req_id,
                        channel_id=ch,
                        role="assistant",
                        event_type="chat.final",
                        content=state.result_text,
                        timestamp=self._now_fn(),
                        mode=mode,
                    )
                if not state.pushed_final and state.result_text and not is_cancelled_ghost:
                    logger.info(
                        "[Cron] scheduling push_update after agent finished "
                        "job=%s run_id=%s text_len=%d",
                        job.id,
                        run_id,
                        len(state.result_text or ""),
                    )
                    push_dt = datetime.fromisoformat(state.push_at_iso)
                    now_dt = datetime.fromtimestamp(self._now_fn(), tz=ZoneInfo(job.timezone))
                    scheduled_dt = max(now_dt, push_dt)
                    self._schedule_event(
                        scheduled_dt,
                        "push_update", job.id, run_id,
                    )

        task = asyncio.create_task(_run_agent(), name=f"cron-run-{job.id}-{run_id}")
        self._run_tasks[run_id] = task
        task.add_done_callback(lambda t: self._log_run_task_done(run_id, t))
        _log_cron_run_phase(
            "run_agent_task_scheduled",
            run_id=run_id,
            job_id=job.id,
            task_name=task.get_name(),
        )

    def _session_has_inflight_followup(self, session_id: str) -> bool:
        """用户已在同一条 ``cron_*`` 上发出普通 chat.send 时，不要拆掉刚续上的槽。"""
        probe = getattr(self._message_handler, "has_inflight_chat_stream", None)
        if not callable(probe):
            return False
        try:
            return bool(probe(session_id))
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] inflight follow-up probe failed session=%s",
                session_id,
                exc_info=True,
            )
            return False

    async def _release_finished_exec_session(self, session_id: str) -> None:
        """定时任务自己的流结束后，立刻释放 Runtime 槽位。

        没有 ``release_session`` 的客户端（本地直连）跳过。释放失败不改变
        run 状态，槽位按 ``session_ttl`` 过期。
        """
        sid = str(session_id or "").strip()
        if not sid:
            return
        if self._session_has_inflight_followup(sid):
            logger.info(
                "[Cron] skip runtime session release; follow-up in flight session=%s",
                sid,
            )
            return
        release = getattr(self._agent_client, "release_session", None)
        if not callable(release):
            return
        try:
            await release(sid)
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Cron] runtime session release failed session=%s",
                sid,
                exc_info=True,
            )

    def _schedule_runtime_session_release(self, session_id: str) -> None:
        """取消路径里调度释放，避免在已取消的任务上再 await。"""
        sid = str(session_id or "").strip()
        if not sid:
            return

        async def _run() -> None:
            await self._release_finished_exec_session(sid)

        task = asyncio.create_task(_run(), name=f"cron-release-{sid}")
        self._runtime_release_tasks.add(task)
        task.add_done_callback(self._runtime_release_tasks.discard)

    async def _record_run_started(self, job: CronJob, state: CronRunState) -> None:
        """运行开始：运行历史表落一行 running 记录（仅企业库调度形态，best-effort）。"""
        if not self._use_db_schedule():
            return
        try:
            from jiuwenswarm.gateway.cron import run_store

            await run_store.upsert_running_run(
                run_id=state.run_id,
                job_id=job.id,
                job_name=job.name,
                service_id=self._service_id,
                agent_id=self._agent_id,
                group_id=str(getattr(job, "group_id", None) or "").strip() or None,
                bot_id=str(getattr(job, "bot_id", None) or "").strip() or None,
                user_id=str(getattr(job, "user_id", None) or "").strip() or None,
                project_id=str(job.project_id or "").strip() or None,
                mode=str(job.mode or CRON_JOB_DEFAULT_MODE).strip() or None,
                fire_at=run_store.iso_to_db(state.push_at_iso),
                started_at=state.started_at,
                exec_session_id=state.exec_session_id or "",
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[CronRun] record start failed job=%s run_id=%s",
                job.id,
                state.run_id,
                exc_info=True,
            )

    async def _record_run_finished(self, job: CronJob, state: CronRunState) -> None:
        """运行终态：回写状态/耗时/摘要/产物快照/工作空间目录（best-effort）。"""
        if not self._use_db_schedule():
            return
        try:
            from jiuwenswarm.gateway.cron import run_store

            status = run_store.resolve_status(state.status, state.error)
            artifacts, _artifact_total = run_store.normalize_artifacts(state.file_items)
            # 任务已被删除时的取消（幽灵）：开跑落下的 running 行无归属
            # 也无消费者，删除该行与「cancelled 跳过远程历史落盘/推送」
            # 的既有口径一致——否则会留下永不结束的 running 孤儿行。
            if status == "aborted" and await self._store.get_job(job.id) is None:
                await run_store.delete_run(state.run_id)
                return
            await run_store.finish_run(
                run_id=state.run_id,
                job_id=job.id,
                job_name=job.name,
                service_id=self._service_id,
                agent_id=self._agent_id,
                group_id=str(getattr(job, "group_id", None) or "").strip() or None,
                bot_id=str(getattr(job, "bot_id", None) or "").strip() or None,
                user_id=str(getattr(job, "user_id", None) or "").strip() or None,
                project_id=str(job.project_id or "").strip() or None,
                mode=str(job.mode or CRON_JOB_DEFAULT_MODE).strip() or None,
                fire_at=run_store.iso_to_db(state.push_at_iso),
                started_at=state.started_at,
                finished_at=state.finished_at,
                exec_session_id=state.exec_session_id or "",
                status=status,
                result_summary=state.result_text,
                file_items=state.file_items,
                error_text=state.error,
            )
            # 完成通知：写给任务创建者（仅 owner 可见）；等待确认单独成一条
            # （request_id 加 :waiting 后缀，与续跑后的终态通知各自独立）；
            # 跳过不打扰。
            if status in ("completed", "aborted", "timeout", "failed", "awaiting_approval"):
                await self._notify_run_finished(job, state, status, artifacts)
        except Exception:  # noqa: BLE001
            logger.warning(
                "[CronRun] record finish failed job=%s run_id=%s",
                job.id,
                state.run_id,
                exc_info=True,
            )

    async def _notify_run_finished(
        self,
        job: CronJob,
        state: CronRunState,
        status: str,
        artifacts: list[dict[str, Any]],
    ) -> None:
        """任务终态/等待确认通知（best-effort，归属人为任务创建者）。"""
        owner = str(getattr(job, "user_id", None) or "").strip()
        if not owner or not (state.exec_session_id or "").strip():
            return
        waiting = status == "awaiting_approval"
        label = {
            "completed": "已完成",
            "aborted": "已中止",
            "timeout": "执行超时",
            "failed": "执行失败",
            "awaiting_approval": "等待确认",
        }.get(status, "已完成")
        try:
            from jiuwenswarm.gateway.notifications import store as notification_store

            await notification_store.record_notification(
                user_id=owner,
                source="cron_run",
                result="aborted" if status == "aborted" else (
                    "failed" if status in ("failed", "timeout") else (
                        "awaiting_approval" if waiting else "completed"
                    )
                ),
                title=f"定时任务「{job.name}」{label}",
                session_id=state.exec_session_id or "",
                # 等待确认与续跑后的终态是两条独立生命周期事件，
                # 幂等键以后缀区分，避免终态通知被去重吞掉。
                request_id=f"{state.run_id}:waiting" if waiting else state.run_id,
                run_id=state.run_id,
                job_id=job.id,
                job_name=job.name,
                artifacts=artifacts,
                # 身份三元组随任务路由：跨租户同名用户的通知互不可见。
                group_id=getattr(job, "group_id", None),
                bot_id=getattr(job, "bot_id", None),
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Notify] cron run notify failed job=%s run_id=%s",
                job.id,
                state.run_id,
                exc_info=True,
            )

    async def _mark_last_session_ready(self, job: CronJob, exec_session_id: str) -> None:
        """Record the execution session after the agent request has accepted it."""
        try:
            await self._store.update_job(job.id, {"last_session_id": exec_session_id})
            job.last_session_id = exec_session_id
        except Exception as lsid_exc:  # noqa: BLE001
            logger.warning(
                "[Cron] update last_session_id failed job=%s: %s", job.id, lsid_exc,
            )

    async def _cancel_cron_team_agent_session(
        self,
        *,
        envelope: Any,
        exec_session_id: str,
        mode: str = "team",
    ) -> None:
        """Stop lingering AgentServer team work after cron stream ends or times out."""
        cancel_fn = getattr(self._message_handler, "_cancel_agent_work_for_session", None)
        if not callable(cancel_fn):
            logger.warning(
                "[Cron] cannot cancel team agent: message_handler missing "
                "_cancel_agent_work_for_session request_id=%s",
                getattr(envelope, "request_id", ""),
            )
            return
        channel_id = str(
            getattr(envelope, "channel", None)
            or getattr(envelope, "channel_id", None)
            or ""
        ).strip()
        cancel_msg = Message(
            id=f"cron-cancel-{getattr(envelope, 'request_id', '')}",
            type="req",
            channel_id=channel_id,
            session_id=exec_session_id,
            params={
                "intent": "cancel",
                "mode": mode,
                "session_id": exec_session_id,
            },
            req_method=ReqMethod.CHAT_CANCEL,
            timestamp=self._now_fn(),
            ok=True,
        )
        try:
            await cancel_fn(
                cancel_msg,
                exec_session_id,
                publish_interrupt_result=False,
                channel_id=channel_id or None,
                cancel_gateway_tasks=False,
            )
            logger.info(
                "[Cron] cancelled team agent session request_id=%s session_id=%s",
                getattr(envelope, "request_id", ""),
                exec_session_id,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning(
                "[Cron] failed to cancel team agent session request_id=%s session_id=%s error=%s",
                getattr(envelope, "request_id", ""),
                exec_session_id,
                exc,
            )

    async def _run_agent_stream_job(
        self,
        *,
        envelope: Any,
        job: CronJob,
        state: CronRunState,
        timeout_seconds: float,
    ) -> tuple[str, bool, bool]:
        """Agent 模式自己消费流：思考、正文和审批卡转到正在看的 ``cron_*``。

        返回 ``(text, ok, awaiting_approval)``。暂停时断开的是调度器这条读取，
        不取消 Agent 上已经暂停的那一轮。``chat.final`` 在 live 上先于
        ``processing=false`` 发出，便于前端覆盖 delta 拼接；跑完后的 ``_on_push``
        仍会再推终稿。
        """
        rid = str(getattr(envelope, "request_id", "") or "")
        sid = str(getattr(envelope, "session_id", "") or "")
        _log_cron_run_phase(
            "chat_send_stream_begin",
            run_id=state.run_id,
            job_id=state.job_id,
            exec_session_id=sid,
            request_id=rid,
            timeout_seconds=timeout_seconds,
        )
        stream_gen = self._agent_client.send_request_stream(envelope)
        final_text = ""
        deltas: list[str] = []
        saw_final = False
        forwarded_final = False
        saw_ask = False
        awaiting = False
        ok = True

        live_seq = 0

        async def _forward_live(payload: dict[str, Any], event_name: str) -> None:
            nonlocal live_seq
            try:
                event_type = EventType(event_name)
            except ValueError:
                return
            live_seq += 1
            # Monotonic seq so the browser can drop stale frames when two /live
            # SSE readers briefly overlap (otherwise CJK deltas can swap, e.g. 令命).
            enriched = dict(payload)
            enriched["live_seq"] = live_seq
            message_id = f"cron-live-{state.run_id}-{live_seq}"
            if event_name == "chat.ask_user_question":
                ask_request_id = str(payload.get("request_id") or rid or "ask")
                message_id = f"cron-ask-{state.run_id}-{ask_request_id}"
            try:
                await self._push_to_targets(
                    job,
                    state,
                    text="",
                    is_placeholder=False,
                    event_type=event_type,
                    payload=enriched,
                    message_id=message_id,
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[Cron] live frame forward failed job=%s run_id=%s event=%s",
                    job.id,
                    state.run_id,
                    event_name,
                    exc_info=True,
                )

        async def _consume() -> None:
            nonlocal final_text, saw_final, forwarded_final, saw_ask, awaiting, ok
            # 首帧标 processing，打开窗口时立刻是「进行中」，而不是空时间线「已完成」。
            await _forward_live(
                {
                    "event_type": "chat.processing_status",
                    "is_processing": True,
                    "current_task": "thinking",
                    "session_id": sid,
                    "request_id": rid,
                },
                "chat.processing_status",
            )
            try:
                async for chunk in stream_gen:
                    payload = chunk.payload if isinstance(chunk.payload, dict) else None
                    event_type = str((payload or {}).get("event_type") or "").strip()
                    if event_type in _CRON_LIVE_FORWARD_EVENTS and isinstance(payload, dict):
                        if event_type == "chat.ask_user_question":
                            saw_ask = True
                        # 等审批时不要转发 is_processing=false，否则前端会先显示「已完成」。
                        if (
                            event_type == "chat.processing_status"
                            and payload.get("is_processing") is False
                        ):
                            continue
                        await _forward_live(payload, event_type)
                        if event_type == "chat.delta":
                            piece = _extract_text_from_agent_payload(payload)
                            if piece:
                                deltas.append(piece)
                    elif event_type == "chat.file" and isinstance(payload, dict):
                        # 产物快照采集：终态时固化进运行历史表（normalize 去重在 store 侧）。
                        # OBS 形态的文件项带原始内网 url，须先转成网关同源代理下载链接，
                        # 否则浏览器端无法访问；转换失败时保留原始项兜底。
                        files = payload.get("files")
                        if isinstance(files, list) and files:
                            collected = [f for f in files if isinstance(f, dict)]
                            # OBS url 形态须转成网关同源代理下载链接（原始内网
                            # url 浏览器不可达）；materialize 会丢弃非 http(s) 项，
                            # 因此按项分流——仅 OBS 项进转换，纯 path / 已带
                            # token 的原样保留，避免同帧混合时本地产物被丢弃。
                            obs_items = [f for f in collected if _file_item_needs_materialize(f)]
                            keep_items = [f for f in collected if not _file_item_needs_materialize(f)]
                            if obs_items:
                                try:
                                    from jiuwenswarm.gateway.message_handler.outbound_file_materialize import (
                                        materialize_outbound_files,
                                    )

                                    converted = materialize_outbound_files(obs_items)
                                    # 白名单拒绝的项不保留原始外链（与出站路径
                                    # 一致：不可信 host 的文件不下发）；
                                    # 转换异常时才保留原始项兜底。
                                    obs_items = converted
                                except Exception:  # noqa: BLE001
                                    pass
                            # 运行内累积设上限：防异常趟（海量 chat.file 帧）
                            # 内存膨胀；快照落库时另截 50 条。
                            from jiuwenswarm.gateway.cron import run_store as _run_store_mod

                            if len(state.file_items) < _run_store_mod.MAX_ACCUMULATED_FILE_ITEMS:
                                state.file_items.extend(keep_items + obs_items)
                    elif event_type == "chat.invocation_paused" or (
                        isinstance(payload, dict) and payload.get("awaiting_user_input")
                    ):
                        awaiting = True
                        # 停读即可。关掉客户端连接不能取消 Agent 上这次暂停。
                        break
                    elif event_type == "chat.error":
                        ok = False
                        error_text = _extract_text_from_agent_payload(payload)
                        if error_text and not saw_final:
                            final_text = error_text
                            saw_final = True
                    elif event_type == "chat.final":
                        text = _extract_text_from_agent_payload(payload)
                        if text:
                            final_text = text
                            saw_final = True
                        # HITL 暂停前也可能有铺垫 final；照常进 live，前端有权限卡时不拆线。
                        if isinstance(payload, dict) and text:
                            await _forward_live(payload, event_type)
                            forwarded_final = True
                    # 真暂停靠 awaiting；saw_ask  alone 不能挡 is_complete，
                    # 否则非 HITL 的 ask 帧会把流拖死，最后还被误判成 awaiting_approval。
                    if bool(getattr(chunk, "is_complete", False)) and not awaiting:
                        break
            finally:
                try:
                    await stream_gen.aclose()
                except Exception:
                    pass

        try:
            await asyncio.wait_for(_consume(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            timeout_min = max(1, int(timeout_seconds // 60))
            logger.warning(
                "[Cron] agent stream timed out after %ss request_id=%s",
                timeout_seconds,
                rid,
            )
            try:
                await stream_gen.aclose()
            except Exception:
                pass
            # 运行历史按"超时"单列一态（区别于执行失败/中止）。
            state.error = "timeout"
            await self._cancel_agent_session(state, reason="timeout")
            try:
                await _forward_live(
                    {
                        "event_type": "chat.processing_status",
                        "is_processing": False,
                        "session_id": sid,
                        "request_id": rid,
                    },
                    "chat.processing_status",
                )
            except Exception:
                pass
            return f"[cron] 任务执行超时（>{timeout_min}min）", False, False
        except Exception:
            logger.warning(
                "[Cron] agent stream failed request_id=%s",
                rid,
                exc_info=True,
            )
            try:
                await stream_gen.aclose()
            except Exception:
                pass
            await self._cancel_agent_session(state, reason="error")
            try:
                await _forward_live(
                    {
                        "event_type": "chat.processing_status",
                        "is_processing": False,
                        "session_id": sid,
                        "request_id": rid,
                    },
                    "chat.processing_status",
                )
            except Exception:
                pass
            raise

        # 只有真正收到 invocation_paused / awaiting_user_input 才算等审批。
        # saw_ask  alone（流已跑完、或非暂停类 ask）必须补 false，否则前端一直转圈。
        if awaiting:
            _log_cron_run_phase(
                "chat_send_stream_paused",
                run_id=state.run_id,
                job_id=state.job_id,
                exec_session_id=sid,
                request_id=rid,
                saw_ask=saw_ask,
            )
            # 等审批：保持 processing=true，不要补 false / 不要补收口 final。
            return "", True, True

        text = final_text if saw_final else "".join(deltas)
        # 正常跑完：先推权威 final，再补 processing=false，避免前端拆 live 后错拼钉死。
        if text and not forwarded_final:
            await _forward_live(
                {
                    "event_type": "chat.final",
                    "content": text,
                    "session_id": sid,
                    "request_id": rid,
                },
                "chat.final",
            )
        # 流里的 is_processing=false 被上面吞掉了（避免审批前误收口）。
        await _forward_live(
            {
                "event_type": "chat.processing_status",
                "is_processing": False,
                "session_id": sid,
                "request_id": rid,
            },
            "chat.processing_status",
        )

        if ok and not text:
            logger.warning(
                "[Cron] agent stream succeeded but result_text empty request_id=%s",
                rid,
            )
            return "[cron] 任务执行完成但未返回结果内容", False, False
        return text, ok, False

    async def _run_unary_cron_job(
        self,
        *,
        envelope: Any,
        timeout_seconds: float,
        state: CronRunState,
    ) -> tuple[str, bool]:
        rid = str(getattr(envelope, "request_id", "") or "")
        sid = str(getattr(envelope, "session_id", "") or "")
        _log_cron_run_phase(
            "chat_send_http_begin",
            run_id=state.run_id,
            job_id=state.job_id,
            exec_session_id=sid,
            request_id=rid,
            timeout_seconds=timeout_seconds,
        )
        try:
            resp = await asyncio.wait_for(
                self._agent_client.send_request(envelope),
                timeout=timeout_seconds,
            )
            text = _extract_text_from_agent_payload(resp.payload)
            ok = bool(resp.ok)
            _log_cron_run_phase(
                "chat_send_http_done",
                run_id=state.run_id,
                job_id=state.job_id,
                exec_session_id=sid,
                request_id=rid,
                ok=ok,
                result_text_len=len(text or ""),
            )
            # 成功但 result_text 为空：响应格式与 _extract_text_from_agent_payload
            # 的识别字段不匹配（如 E2A result 非 dict、或字段名不在 error/content/
            # heartbeat/text 之内）。若放任空字符串进入 state.result_text，会触发
            # _on_push_update 的 "empty result_text" 跳过 → 真实结果永不补发、
            # 占位永久留在界面。这里降级为失败并生成可见文案，触发 error 兜底通道。
            if ok and not text:
                payload_keys = (
                    list(resp.payload.keys())
                    if isinstance(resp.payload, dict)
                    else type(resp.payload).__name__
                )
                logger.warning(
                    "[Cron] unary succeeded but result_text empty request_id=%s payload_keys=%s",
                    getattr(envelope, "request_id", ""),
                    payload_keys,
                )
                return "[cron] 任务执行完成但未返回结果内容", False
            return text, ok
        except asyncio.TimeoutError:
            timeout_min = max(1, int(timeout_seconds // 60))
            _log_cron_run_phase(
                "chat_send_http_timeout",
                run_id=state.run_id,
                job_id=state.job_id,
                exec_session_id=sid,
                request_id=rid,
                timeout_seconds=timeout_seconds,
            )
            logger.warning(
                "[Cron] unary request timed out after %ss request_id=%s",
                timeout_seconds,
                getattr(envelope, "request_id", ""),
            )
            # asyncio.wait_for 超时仅取消 gateway 端等待协程，AgentServer 端
            # 的 task 不受影响会继续跑到完成——飞书等渠道会先收到"超时"文案，
            # 但任务实际仍在后台正常完成，结果回到 gateway 时已无人接收而被
            # 丢弃（用户反馈"超时但结果正常完成"的矛盾现象）。对齐 team 流式
            # 超时分支（_run_team_stream_job）主动发 CHAT_CANCEL，让后端真正停止。
            await self._cancel_agent_session(state, reason="timeout")
            return f"[cron] 任务执行超时（>{timeout_min}min）", False

    async def _run_team_stream_job(
        self,
        *,
        envelope: Any,
        exec_session_id: str,
        cron_meta: dict[str, Any],
        timeout_seconds: float,
    ) -> tuple[str, bool]:
        """Run a team-mode cron job via streaming so SwarmFlow events reach the TUI."""
        request_metadata = dict(envelope.channel_context or {})
        request_metadata.setdefault("source", "cron")
        request_metadata.setdefault("cron", cron_meta)

        round_state = new_cron_team_round_state()
        consume_meta: dict[str, Any] = {"ok": True, "ended_early": False}
        stream_gen = self._agent_client.send_request_stream(envelope)

        async def _consume() -> tuple[str, bool]:
            publish_chunk = getattr(self._message_handler, "publish_stream_chunk", None)
            if publish_chunk is None:
                logger.warning(
                    "[Cron] message_handler.publish_stream_chunk unavailable; "
                    "team stream chunks will not be forwarded request_id=%s",
                    getattr(envelope, "request_id", ""),
                )
            try:
                async for chunk in stream_gen:
                    if callable(publish_chunk):
                        await publish_chunk(
                            chunk,
                            session_id=exec_session_id,
                            request_metadata=request_metadata,
                        )
                    payload = chunk.payload if isinstance(chunk.payload, dict) else None
                    event_type = str((payload or {}).get("event_type") or "").strip()
                    if payload:
                        apply_cron_team_round_event(round_state, payload)
                        if event_type == "chat.error":
                            consume_meta["ok"] = False
                        # _extract_workflow_result_text normalizes result JSON and
                        # walks phases; run it after apply_cron_team_round_event so
                        # the richer value wins over the plain summary fallback.
                        if event_type == "workflow.updated":
                            workflow_text = _extract_workflow_result_text(payload)
                            if workflow_text:
                                round_state["workflow_text"] = workflow_text
                    if cron_team_round_should_end(
                        round_state,
                        chunk_complete=bool(chunk.is_complete),
                    ):
                        consume_meta["ended_early"] = not chunk.is_complete
                        break
            finally:
                try:
                    await stream_gen.aclose()
                except Exception:
                    pass

            text = _pick_cron_team_result_text(
                leader_text=str(round_state.get("leader_text") or ""),
                workflow_text=str(round_state.get("workflow_text") or ""),
            )
            if _is_cron_team_result_insufficient(text=text):
                return "[cron] 定时任务未产生有效报告", False
            return text, bool(consume_meta["ok"])

        try:
            text, ok = await asyncio.wait_for(
                _consume(),
                timeout=timeout_seconds,
            )
            if consume_meta.get("ended_early"):
                await self._cancel_cron_team_agent_session(
                    envelope=envelope,
                    exec_session_id=exec_session_id,
                )
            return text, ok
        except asyncio.TimeoutError:
            logger.warning(
                "[Cron] team stream timed out after %ss request_id=%s",
                timeout_seconds,
                getattr(envelope, "request_id", ""),
            )
            try:
                await stream_gen.aclose()
            except Exception:
                pass
            await self._cancel_cron_team_agent_session(
                envelope=envelope,
                exec_session_id=exec_session_id,
            )
            timeout_min = max(1, int(timeout_seconds // 60))
            return _resolve_cron_team_timeout_result(
                leader_text=str(round_state.get("leader_text") or ""),
                workflow_text=str(round_state.get("workflow_text") or ""),
                workflow_completed=bool(round_state.get("workflow_completed")),
                timeout_min=timeout_min,
            )
        except Exception:
            logger.warning(
                "[Cron] team stream failed request_id=%s",
                getattr(envelope, "request_id", ""),
                exc_info=True,
            )
            try:
                await stream_gen.aclose()
            except Exception:
                pass
            await self._cancel_cron_team_agent_session(
                envelope=envelope,
                exec_session_id=exec_session_id,
            )
            raise

    async def _on_push(self, job: CronJob, run_id: str) -> None:
        # proactive.tick 的结果在 wake 分支已同步产出：有推荐时由
        # trigger_main_agent → send_push 直接推送内容；无推荐时静默。
        # push 事件不再推 result_text 或"正在执行中"占位，避免 wake 的
        # tick_now 还在跑（LLM 耗时）时误推占位消息。
        if getattr(job, "mode", None) == "proactive.tick":
            return
        state = self._runs.get(run_id)
        if state is None:
            tz = ZoneInfo(job.timezone)
            try:
                push_ts = int(run_id.split(":")[-1])
            except Exception:
                push_ts = int(self._now_fn())
            push_dt = datetime.fromtimestamp(push_ts, tz=tz)
            wake_dt = push_dt - timedelta(seconds=max(0, int(job.wake_offset_seconds or 0)))
            state = CronRunState(
                run_id=run_id,
                job_id=job.id,
                wake_at_iso=wake_dt.isoformat(),
                push_at_iso=push_dt.isoformat(),
                job_name=job.name,
                targets=job.targets,
                session_id=job.session_id,
                chat_type=job.chat_type,
                timezone=job.timezone,
            )
            await self._assign_run(run_id, state)

        if state.pushed_final:
            return
        if state.status in ("awaiting_approval", "skipped"):
            logger.info(
                "[Cron] _on_push skipped: %s job=%s run_id=%s",
                state.status, job.id, run_id,
            )
            return

        if state.result_text:
            await self._push_to_targets(job, state, text=state.result_text, is_placeholder=False)
            state.pushed_final = True
            return

        # Not ready: send placeholder
        # 幂等保护：reload 或 push reschedule 可能对同一 run_id 重复排入 push 事件，
        # 若 result_text 仍为空会反复推占位。已推过就不再推。
        if state.placeholder_sent:
            logger.info(
                "[Cron] _on_push skipped placeholder: already sent run_id=%s job=%s",
                run_id, job.id,
            )
            return
        placeholder = f"{job.name} 正在执行中，结果稍后补发（push_at={state.push_at_iso}）"
        await self._push_to_targets(job, state, text=placeholder, is_placeholder=True)
        state.placeholder_sent = True

    async def _on_push_update(self, job: CronJob, run_id: str) -> None:
        state = self._runs.get(run_id)
        if state is None:
            logger.info("[Cron] push_update skipped: no state job=%s run_id=%s", job.id, run_id)
            return
        if state.pushed_final:
            logger.info("[Cron] push_update skipped: already pushed_final job=%s run_id=%s", job.id, run_id)
            return
        if not state.result_text:
            logger.info("[Cron] push_update skipped: empty result_text job=%s run_id=%s", job.id, run_id)
            return
        logger.info(
            "[Cron] push_update start job=%s run_id=%s text_len=%d",
            job.id,
            run_id,
            len(state.result_text or ""),
        )
        await self._push_to_targets(job, state, text=state.result_text, is_placeholder=False)
        state.pushed_final = True
        logger.info("[Cron] push_update done job=%s run_id=%s", job.id, run_id)

    async def _push_to_targets(
        self,
        job: CronJob,
        state: CronRunState,
        *,
        text: str,
        is_placeholder: bool,
        event_type: EventType = EventType.CHAT_FINAL,
        payload: dict | None = None,
        message_id: str | None = None,
    ) -> None:
        _log = logger.debug if event_type in _CRON_QUIET_PUSH_EVENTS else logger.info
        _log(
            "[Cron] push_to_targets job=%s run_id=%s channel=%s is_placeholder=%s text_len=%d status=%s event=%s",
            job.id,
            state.run_id,
            (job.targets or "").strip(),
            bool(is_placeholder),
            len(text or ""),
            state.status,
            getattr(event_type, "value", event_type),
        )
        broadcast_text = _format_cron_broadcast_text(
            job_name=job.name,
            text=text,
            is_placeholder=is_placeholder,
        )
        cron_meta = {
            "job_id": job.id,
            "job_name": job.name,
            "run_id": state.run_id,
            "push_at": state.push_at_iso,
            "wake_at": state.wake_at_iso,
            "exec_channel_id": state.exec_channel_id,
            "exec_session_id": state.exec_session_id,
            "is_placeholder": bool(is_placeholder),
            "status": state.status,
        }
        if payload is None:
            payload_extra = {
                "content": broadcast_text,
                "cron": cron_meta,
            }
        else:
            payload_extra = dict(payload)
            payload_extra["cron"] = cron_meta
            if state.exec_session_id:
                payload_extra["session_id"] = state.exec_session_id
                payload_extra["exec_session_id"] = state.exec_session_id
        channel_id = (job.targets or "").strip()
        if not channel_id:
            # targets 为空：占位/真实结果/push_update 补发均会在此静默丢失。
            # 不 raise 以免中断事件循环，但必须留日志让问题可见（历史 bug：
            # agent 跑完用户却看不到任何消息）。
            logger.warning(
                "[Cron] push skipped: empty targets job=%s run_id=%s is_placeholder=%s status=%s",
                job.id, state.run_id, bool(is_placeholder), state.status,
            )
            return

        # 企业飞书：优先用作业里绑定的 SessionMap session_id（feishu::chat_id::bot_id::...），
        # 避免多群共用 bot 时误用 config 中的 last_*（最近一条消息的会话）。
        # TUI：不绑定 session_id，否则 TUI 重启后新 session_id 与旧不同，消息会被前端过滤。
        # Web：不绑定 session_id——WebChannel.send 对带 payload.cron 的推送会广播给所有 web 客户端，
        # 绑定旧 session_id 反而会让前端 shouldHandleSessionEvent 因 session 不匹配而丢弃。
        # 关闭 tab/换设备后旧会话再无连接，置空 session_id 让消息进当前活跃会话流。
        metadata: dict | None = None
        msg_session_id: str | None = None
        routing_sid = str(getattr(job, "session_id", None) or "").strip()
        if routing_sid and channel_id != "tui" and channel_id != "web":
            msg_session_id = routing_sid
        if channel_id.startswith("feishu_enterprise:") and routing_sid and "::" in routing_sid:
            parts = routing_sid.split("::")
            if len(parts) >= 3 and parts[0] == "feishu":
                chat_part = str(parts[1] or "").strip()
                if chat_part:
                    metadata = {"feishu_chat_id": chat_part}
                    if len(parts) >= 6:
                        open_part = str(parts[3] or "").strip()
                        if open_part:
                            metadata["feishu_open_id"] = open_part
                    msg_session_id = chat_part

        # 钉钉：优先用作业绑定的发起会话（Issue #2449）。
        # Gateway 内部会话 ID（dingtalk_…）不能当 staffId，此时留空走下方 last_* 兜底。
        if channel_id == "dingtalk" and routing_sid and metadata is None:
            bound = resolve_dingtalk_push_metadata(routing_sid)
            if bound is not None:
                metadata = dict(bound)
                sender = str(bound.get("dingtalk_sender_id") or "").strip()
                if is_usable_dingtalk_staff_id(sender):
                    # 保留 msg_session_id 为 job.session_id（可能是内部会话），
                    # 仅在 binding 场景用真实 staff 作为发送目标已写入 metadata。
                    pass

        # 针对 feishu/xiaoyi/whatsapp/dingtalk：从 config.yaml 取最近一次可回发的平台身份，写入 metadata
        # 这样即使 cron 推送没有 session_id，也能让 Channel.send 正常路由到对应会话。
        if metadata is None:
            channels_cfg: dict = {}
            ch_cfg: dict = {}
            try:
                from jiuwenswarm.common.config import get_config_raw

                cfg = get_config_raw() or {}
                channels_cfg = cfg.get("channels") or {}
                ch_cfg = channels_cfg.get(channel_id) or {}
                if channel_id == "feishu" or channel_id.startswith("feishu:"):
                    # V2 多应用：从 apps 列表取对应 app 的 last_*（而非平铺字段）
                    target_app_id = str(getattr(job, "app_id", None) or "").strip()
                    if not target_app_id:
                        if channel_id.startswith("feishu:") and not channel_id.startswith("feishu_enterprise:"):
                            target_app_id = channel_id.split(":", 1)[1].strip()
                    apps = ch_cfg.get("apps") or []
                    if isinstance(apps, list):
                        for app in apps:
                            if not isinstance(app, dict):
                                continue
                            if target_app_id and app.get("app_id") != target_app_id:
                                continue
                            if not target_app_id and not app.get("is_default", False):
                                continue
                            last_chat_id = str(app.get("last_chat_id") or "").strip()
                            last_open_id = str(app.get("last_open_id") or "").strip()
                            if last_chat_id or last_open_id:
                                metadata = {
                                    "feishu_chat_id": last_chat_id,
                                    "feishu_open_id": last_open_id,
                                }
                            break
                    # 兜底：如果 apps 列表为空或无匹配，回退到旧平铺字段
                    if metadata is None:
                        last_chat_id = str(ch_cfg.get("last_chat_id") or "").strip()
                        last_open_id = str(ch_cfg.get("last_open_id") or "").strip()
                        if last_chat_id or last_open_id:
                            metadata = {
                                "feishu_chat_id": last_chat_id,
                                "feishu_open_id": last_open_id,
                            }
                elif channel_id.startswith("feishu_enterprise:"):
                    app_id = channel_id.split(":", 1)[1].strip()
                    enterprise_cfg = channels_cfg.get("feishu_enterprise") or {}
                    if isinstance(enterprise_cfg, dict) and app_id:
                        for _, bot_cfg in enterprise_cfg.items():
                            if not isinstance(bot_cfg, dict):
                                continue
                            bot_app_id = str(bot_cfg.get("app_id") or "").strip()
                            if bot_app_id != app_id:
                                continue
                            last_chat_id = str(bot_cfg.get("last_chat_id") or "").strip()
                            last_open_id = str(bot_cfg.get("last_open_id") or "").strip()
                            if last_chat_id or last_open_id:
                                metadata = {
                                    "feishu_chat_id": last_chat_id,
                                    "feishu_open_id": last_open_id,
                                }
                            break
                elif channel_id == "xiaoyi":
                    last_session_id = str(ch_cfg.get("last_session_id") or "").strip()
                    last_task_id = str(ch_cfg.get("last_task_id") or "").strip()
                    if last_session_id or last_task_id:
                        metadata = {
                            "xiaoyi_session_id": last_session_id,
                            "xiaoyi_task_id": last_task_id,
                        }
                elif channel_id == "whatsapp":
                    last_jid = str(ch_cfg.get("last_jid") or "").strip()
                    if last_jid:
                        metadata = {
                            "whatsapp_jid": last_jid,
                        }
                elif channel_id == "wecom":
                    last_chat_id = str(ch_cfg.get("last_chat_id") or "").strip()
                    last_user_id = str(ch_cfg.get("last_user_id") or "").strip()
                    if last_chat_id or last_user_id:
                        metadata = {
                            "wecom_chat_id": last_chat_id,
                            "wecom_user_id": last_user_id,
                        }
                elif channel_id == "wechat":
                    last_user_id = str(ch_cfg.get("last_user_id") or "").strip()
                    last_context_token = str(ch_cfg.get("last_context_token") or "").strip()
                    if last_user_id:
                        metadata = {
                            "wechat_user_id": last_user_id,
                            "reply_to_user_id": last_user_id,
                        }
                        if last_context_token:
                            metadata["wechat_context_token"] = last_context_token
                            metadata["context_token"] = last_context_token
                elif channel_id == "dingtalk":
                    last_sender_id = str(ch_cfg.get("last_sender_id") or "").strip()
                    last_conversation_id = str(ch_cfg.get("last_conversation_id") or "").strip()
                    last_conversation_type = str(ch_cfg.get("last_conversation_type") or "").strip()
                    # 钉钉 send() 依赖 metadata 决定单聊/群聊（conversation_type + conversation_id）。
                    # sender_id 作为单聊兜底接收者；群聊以 conversation_id 为主。
                    if last_sender_id or last_conversation_id:
                        metadata = {
                            "dingtalk_sender_id": last_sender_id,
                            "dingtalk_chat_id": last_conversation_id,
                            "conversation_id": last_conversation_id,
                            "conversation_type": last_conversation_type or "1",
                        }
            except Exception:
                metadata = None

        if metadata is None:
            metadata = {}
        if channel_id == "dingtalk":
            # 仅用可用的钉钉 staffId / delivery binding 补路由；禁止把 dingtalk_… 内部会话当 staffId。
            if routing_sid and not str(metadata.get("dingtalk_sender_id") or "").strip():
                bound = resolve_dingtalk_push_metadata(routing_sid)
                if bound and is_usable_dingtalk_staff_id(bound.get("dingtalk_sender_id")):
                    metadata["dingtalk_sender_id"] = bound["dingtalk_sender_id"]
                    if not str(metadata.get("conversation_id") or "").strip():
                        metadata["conversation_id"] = bound.get("conversation_id") or ""
                        metadata["dingtalk_chat_id"] = bound.get("dingtalk_chat_id") or ""
                    if not str(metadata.get("conversation_type") or "").strip():
                        metadata["conversation_type"] = bound.get("conversation_type") or "1"
            # 若 metadata 里误塞了内部会话 ID，清掉以免 batchSend 报 staffId.notExisted。
            if not is_usable_dingtalk_staff_id(metadata.get("dingtalk_sender_id")):
                metadata.pop("dingtalk_sender_id", None)
            if not str(metadata.get("conversation_type") or "").strip():
                metadata["conversation_type"] = "1"

        # 获取 group_digital_avatar 和 my_user_id 配置
        _group_digital_avatar = False
        _my_user_id = ""
        if channel_id == "wecom":
            _group_digital_avatar = bool(ch_cfg.get("group_digital_avatar") or False)
            _my_user_id = str(ch_cfg.get("my_user_id") or "").strip()
        elif channel_id == "feishu":
            _group_digital_avatar = bool(ch_cfg.get("group_digital_avatar") or False)
            _my_user_id = str(ch_cfg.get("my_user_id") or "").strip()
        elif channel_id.startswith("feishu_enterprise:"):
            app_id = channel_id.split(":", 1)[1].strip()
            enterprise_cfg = channels_cfg.get("feishu_enterprise") or {}
            if isinstance(enterprise_cfg, dict) and app_id:
                for _, bot_cfg in enterprise_cfg.items():
                    if not isinstance(bot_cfg, dict):
                        continue
                    bot_app_id = str(bot_cfg.get("app_id") or "").strip()
                    if bot_app_id != app_id:
                        continue
                    _group_digital_avatar = bool(bot_cfg.get("group_digital_avatar") or False)
                    _my_user_id = str(bot_cfg.get("my_user_id") or "").strip()
                    break

        if _group_digital_avatar and _my_user_id:
            # 判断定时任务是在群聊还是私聊中创建的
            # 优先使用 job.chat_type（创建时保存的），如果没有则尝试从 session_id 推断
            _is_cron_from_group = job.chat_type == "group"

            # 只有同时满足以下条件才启用 IMOutboundPipeline 路由决策：
            # 1. 开启了 group_digital_avatar
            # 2. 配置了 my_user_id
            # 3. 定时任务是在群聊中创建的（私聊创建的任务直接推送，不走路由决策）
            if _is_cron_from_group:
                # 不在此处硬编码 reply_scope，交由 IMOutboundPipeline 根据内容决定 DM 还是群聊。
                # 只需补充 outbound pipeline 所需的 metadata 前置条件：
                #   - chat_type=group（pipeline 仅对群聊做路由决策）
                #   - reply_candidate_feishu_open_id / reply_candidate_reason（pipeline 需要知道目标用户）
                metadata["chat_type"] = "group"
                if channel_id == "wecom":
                    metadata["reply_wecom_user_id"] = _my_user_id
                elif channel_id == "feishu" or channel_id.startswith("feishu_enterprise:"):
                    metadata["reply_candidate_feishu_open_id"] = _my_user_id
                metadata["reply_candidate_reason"] = "cron_target_user"
                metadata["reply_target_name"] = _my_user_id
                # 标记为定时任务消息，避免在群聊中重复发送确认消息
                metadata["is_cron_job"] = True
                logger.info(
                    "[Cron] 定时任务创建于群聊，启用 IMOutboundPipeline 路由决策: my_user_id=%s channel=%s job_id=%s",
                    _my_user_id, channel_id, job.id,
                )
            else:
                logger.info(
                    "[Cron] 定时任务创建于私聊，跳过 IMOutboundPipeline 路由决策: job.chat_type=%s channel=%s job_id=%s",
                    job.chat_type, channel_id, job.id,
                )

        _msg_app_id = str(getattr(job, "app_id", None) or "").strip() or None
        msg = Message(
            id=message_id or f"cron-push-{state.run_id}-{channel_id}",
            type="event",
            channel_id=channel_id,
            session_id=msg_session_id,
            params={},
            timestamp=self._now_fn(),
            ok=True,
            payload=payload_extra,
            event_type=event_type,
            metadata=metadata,
            group_digital_avatar=_group_digital_avatar,
            app_id=_msg_app_id,
        )
        # live 扇出与 WebChannel 投递解耦：企业版 HTTP 无 WS，不能因 channel 发送失败丢思考/审批帧。
        self._mirror_cron_execution_live(state, event_type, payload_extra)
        await self._message_handler.publish_robot_messages(msg)

    @staticmethod
    def _mirror_cron_execution_live(
        state: CronRunState,
        event_type: EventType,
        payload: dict | None,
    ) -> None:
        """Copy a cron frame onto the live bus for the open ``cron_*`` window."""
        sid = str(getattr(state, "exec_session_id", "") or "").strip()
        if not sid or not isinstance(payload, dict):
            return
        name = event_type.value if isinstance(event_type, EventType) else str(event_type)
        if name not in _CRON_LIVE_MIRROR_EVENTS:
            return
        cron_meta = payload.get("cron")
        if isinstance(cron_meta, dict) and cron_meta.get("is_placeholder"):
            return
        from jiuwenswarm.gateway.cron.live_bus import cron_live_bus

        cron_live_bus.publish(sid, {
            "type": "event",
            "event": name,
            "payload": payload,
        })
        # Finished runs must not leave deltas/finals in the replay buffer: a later
        # page refresh would replay them over history and replace the newest
        # follow-up answer with the first cron-run answer.
        if name == "chat.processing_status" and payload.get("is_processing") is False:
            cron_live_bus.clear_session(sid)
        elif name == "chat.final":
            cron_live_bus.clear_session(sid)
