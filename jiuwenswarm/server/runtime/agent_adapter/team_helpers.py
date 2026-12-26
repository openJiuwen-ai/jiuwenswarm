# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team agent streaming helpers."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Optional


from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.paths import (
    get_agent_teams_home,
    independent_member_workspace,
    team_home,
)
from openjiuwen.agent_teams.runtime import RunActionKind
from openjiuwen.agent_teams.runtime.background_task_controller import BackgroundTaskController
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.agent_teams.monitor import TeamStreamLogger
from openjiuwen.core.runner import Runner
from openjiuwen.core.runner.team_runner import _global_runner as _get_global_team_runner
from openjiuwen.core.common.logging import server_logger
from openjiuwen.harness import DeepAgent

from jiuwenswarm.agents.harness.team import TeamManager, get_team_manager
from jiuwenswarm.agents.harness.team.team_session_scope import TeamMonitorAttachOptions
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.log_preview import DEFAULT_PREVIEW_MAX_CHARS, preview_text
from jiuwenswarm.common.cron_team_completion import (
    _cron_solo_harness_end_pending,
    _drain_cron_delegation_grace_events,
    apply_cron_team_round_event,
    cron_team_round_should_end,
    new_cron_team_round_state,
)
from jiuwenswarm.agents.harness.team.handlers.workflow_monitor_handler import WorkflowMonitorHandler
from jiuwenswarm.agents.harness.team.handlers.workflow_state import WorkflowRunState
from jiuwenswarm.server.runtime.session.session_metadata import (
    build_server_push_message,
    get_session_metadata,
    increment_session_round_count,
    update_session_metadata,
)
from jiuwenswarm.server.runtime.session.session_history import append_history_record
from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import TeamMonitorHandler
from jiuwenswarm.server.utils.stream_utils import build_chat_error_event, parse_stream_chunk
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter.evolution_helpers import (
    EvolutionProgressStatus,
    EvolutionPushContext,
    TEAM_EVOLUTION_EVENT_TIMEOUT_SEC,
    TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES,
    TEAM_EVOLUTION_HIDDEN_STAGE,
    TEAM_EVOLUTION_IDLE_SLEEP_SEC,
    TEAM_EVOLUTION_SLASH_WARNING_PHRASES,
    TEAM_EVOLUTION_START_MESSAGE,
    TEAM_EVOLUTION_START_STAGE,
    broadcast_evolution_progress,
    build_evolution_status_update,
    event_type,
    evolution_outcome_from_event,
    evolution_progress_status_from_event,
    evolution_slash_command_name,
    evolution_slash_result,
    extract_evolution_request_id,
    group_evolution_approvals,
    is_evolution_outcome_event,
    make_team_evolution_cycle_request_id,
    progress_for_request,
    push_evolution_event,
    push_evolution_status,
    resolve_evolution_event_timeout_sec,
    team_evolution_end_update,
    terminal_progress_from_events,
    terminal_stage,
    visible_evolution_progress_from_events,
)
from jiuwenswarm.server.runtime.agent_adapter.evolution_slash import (
    EvolutionSlashContext,
    handle_evolution_slash_command,
)

logger = logging.getLogger(__name__)

# Waiter + cron-team-completion state lives on the singleton TeamManager
# (TeamManager._pending_waiters / TeamManager._cron_team_completion), indexed
# by session_id. TeamManager is process-wide and shared across channels, so a
# bridged follow-up (e.g. /join from feishu while the web stream is alive)
# finds the originating channel's waiter regardless of arrival channel. There
# is no module-level global waiter registry — reach it via
# get_team_manager(channel_id) or the team_manager handle passed in.
_WORKFLOW_RUNS_STATE_KEY = "workflow_runs"
_SESSION_SWARMFLOW_CONFIG_KEY = "session_swarmflow_config"


def get_background_task_controller(session_id: str) -> BackgroundTaskController:
    """Return the session's BackgroundTaskController (owned by TeamManager)."""
    return get_team_manager(None).get_background_task_controller(session_id)


def classify_swarmflow_control_miss(
    channel_id: str, session_id: str, run_id: str,
) -> dict | None:
    """Classify a swarmflow control miss into the run's authoritative state.

    The controller registry only answers "no live handle" — it cannot tell a
    naturally-terminal run (user clicking a stale running/paused card) from
    one lost to a process restart. Recover the authoritative ``status`` from
    the workflow handler's in-memory states, then the session-metadata disk
    snapshot, and return ``{"error", "status"}`` for the caller's ok=False
    payload. Returns ``None`` when no state is found anywhere (true not-found).
    """
    run_state = None
    try:
        wf_handler = get_team_manager(channel_id).get_workflow_handler(session_id)
        if wf_handler is not None:
            run_state = wf_handler.get_run_states().get(run_id)
        if run_state is None:
            restored = restore_workflow_runs(session_id)
            if restored:
                run_state = restored.get(run_id)
    except Exception as exc:
        logger.warning(
            "[swarmflow] control miss classification failed "
            "session_id=%s run_id=%s: %s",
            session_id, run_id, exc,
        )
        return None
    if run_state is None:
        return None
    error = (
        f"workflow already {run_state.status}"
        if run_state.is_terminal
        else f"workflow is {run_state.status} but no live control handle"
    )
    return {"error": error, "status": run_state.status}


def persist_session_swarmflow_config(session_id: str, config: dict) -> None:
    """Persist session-level swarmflow config to session metadata.

    ``config`` is ``{enable_swarmflow: bool, swarmflow_budget: int | None}``.
    Mirrors persist_session_budget style (read-modify-write, no-op on read failure).
    TARGET ``_enqueue_write`` has no ``merge_fields``; sync_write avoids losing the
    toggle when a following agent_group binding replaces the whole file.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        logger.warning(
            "[TeamHelpers] skipping session_swarmflow_config persist: "
            "failed to read session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_SESSION_SWARMFLOW_CONFIG_KEY] = config
    _enqueue_write(session_id, metadata, sync_write=True)


def restore_session_swarmflow_config(session_id: str) -> dict | None:
    """Restore session-level swarmflow config from session metadata, or None."""
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata
    metadata = _read_metadata(session_id, cache_bust=True)
    config = metadata.get(_SESSION_SWARMFLOW_CONFIG_KEY)
    return config if isinstance(config, dict) else None


def _coerce_budget(value) -> int | None:
    """Coerce a raw budget value to a positive int, else None."""
    if value is None:
        return None
    try:
        n = int(value)
    except (ValueError, TypeError):
        return None
    return n if n > 0 else None


def _resolve_session_swarmflow_config(
    params: dict | None,
    config_base: dict,
    *,
    session_id: str,
    project_dir: str | None = None,
) -> dict | None:
    """Resolve session-level swarmflow overlay fields.

    Returns ``None`` (or a partial dict) so callers only overlay keys that are
    true session overrides. Team-section ``enable_swarmflow`` /
    ``swarmflow_budget`` / ``worktree`` already land on ``TeamAgentSpec`` via
    ``config_loader``; re-emitting hard-coded ``modes.team.jiuwen_team`` here
    would silently overwrite other team templates and drift from
    ``resolve_team_section_for_admission``.

    Priority for enable/budget: request params > metadata persisted.
    No params and no metadata → leave those keys off the overlay.

    ``swarmflow_budget`` is only emitted when the source carries a positive
    int. A missing / null / non-positive budget must not put the key on the
    overlay — otherwise ``get_swarm_enriched_team_spec`` would see the key,
    take the ``else: spec.swarmflow_budget = None`` path, and wipe the team
    template budget (then persistence would cement the wipe).

    ``swarmflow_worktree`` is not a client choice: project directory selected
    → arm isolation (``True``); absent → omit the key so the team config's
    worktree section is kept (``None`` / missing, not forced ``False``).
    """
    _ = config_base  # retained for call-site compatibility; not a fallback source
    result: dict[str, Any] = {}
    source = "none"

    if params and params.get("enable_swarmflow") is not None:
        result["enable_swarmflow"] = bool(params.get("enable_swarmflow"))
        budget = _coerce_budget(params.get("swarmflow_budget"))
        if budget is not None:
            result["swarmflow_budget"] = budget
        source = "request params"
    else:
        persisted = restore_session_swarmflow_config(session_id)
        if persisted is not None:
            result["enable_swarmflow"] = bool(persisted.get("enable_swarmflow", False))
            budget = _coerce_budget(persisted.get("swarmflow_budget"))
            if budget is not None:
                result["swarmflow_budget"] = budget
            source = "metadata"

    if str(project_dir or "").strip():
        result["swarmflow_worktree"] = True

    if not result:
        logger.info(
            "[TeamHelpers] swarmflow config (source=none, session=%s): no session overlay",
            session_id,
        )
        return None

    logger.info(
        "[TeamHelpers] swarmflow config (source=%s, session=%s): %s",
        source, session_id, result,
    )
    return result


_SESSION_BUDGET_STATE_KEY = "session_budget"

_TEAM_CREATE_KINDS = {
    RunActionKind.CREATE.value,
    RunActionKind.NEW_TEAM_IN_SESSION.value,
}
_HIDE_DM_PREFIX = "/hide_dm"
_STREAM_TRACE_ENV_KEY = "JIUWENSWARM_TEAM_STREAM_TRACE"
# When set to "true", non-leader teammate frames are filtered out in team
# streaming so the frontend only receives leader output.
_HIDE_TEAMMATE_ENV_KEY = "JIUWENSWARM_TEAM_HIDE_TEAMMATE"
# /debug 剥离原语与 Agent/Code 共享（debug_trace.directives），消除两份实现。
# 别名保持 _DEBUG_PREFIX / _strip_directive 不变，_extract_query_directives 零改动。
from jiuwenswarm.server.runtime.debug_trace.directives import (
    DEBUG_PREFIX as _DEBUG_PREFIX,
    strip_slash_directive as _strip_directive,
)
_FOLLOWUP_INTERACT_BOUNDARY_TIMEOUT_SEC = 10.0
_FOLLOWUP_INTERACT_POLL_INTERVAL_SEC = 0.05
# 拆除在途等待上限：cancel 清理（settle→stop→finalize）事故实测 ~37s（30 人
# 团队可达 ~53s），留足余量。超时则回退既有 interact 路径——仍有 reclassify
# 归一化 + 终态如实报错两道兜底，不无限阻塞"继续"。
_FOLLOWUP_CANCEL_SETTLE_TIMEOUT_SEC = 120.0


def _safe_team_path_segment(value: str, fallback: str = "_") -> str:
    """Sanitize a value into one path segment for team workspace paths."""
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    normalized = normalized.strip("._-")
    return normalized[:96] or fallback


def _team_hide_teammate_enabled() -> bool:
    """Return whether non-leader teammate frames should be filtered out in team mode."""
    return os.environ.get(_HIDE_TEAMMATE_ENV_KEY, "").strip().lower() == "true"


def _parse_team_stream_chunk(chunk: Any, *, _has_streamed_content: bool = False) -> dict[str, Any] | None:
    """Team stream parser: keep formatting-only deltas (newlines) for Markdown tables.

    Delivery terminal events from ``agent-core`` are normalized here through
    :func:`format_delivery_result` before the generic chunk parser sees them:
    their carrier shape varies (explicit ``team.delivery_result`` marker, a
    ``DeliveryOutcome`` object, or a raw status record), and every downstream
    consumer relies on one canonical ``{event_type, delivery}`` event.

    Only forward kwargs that the current ``parse_stream_chunk`` callable accepts so
    unit tests that monkeypatch a one-arg stub keep working.
    """
    delivery_record = _extract_delivery_result(chunk)
    if delivery_record is not None:
        return format_delivery_result(delivery_record)
    kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(parse_stream_chunk).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_var_kw or "_has_streamed_content" in params:
        kwargs["_has_streamed_content"] = _has_streamed_content
    if accepts_var_kw or "preserve_whitespace" in params:
        kwargs["preserve_whitespace"] = True
    return parse_stream_chunk(chunk, **kwargs)


_INTERACT_REASON_ERROR_MAP: dict[str, str] = {
    "stopping": "Team is still stopping; please retry after cleanup completes",
    "not_active": "Team is initializing, please try again later",
    "session_mismatch": "Session state mismatch, please refresh and retry",
    "gate_closed": "Team is shutting down, please try again later",
    "unknown_human_agent": "Member not found, please check the name",
    "human_agent_not_enabled": "Human agent is not yet available, please try again later",
    "no_team_backend": "Team backend not ready, please try again later",
    "agent_unavailable": "Target member not available, please check the member name",
}

# ── fan_out 规则（表驱动）──────────────────────────────────────
# 所有 team 事件均显式产出 fan_out，godview 始终在 fan_out 中（不靠 Gateway 兜底）。
# 规则按两个独立维度组织，分别用一张表：
#   1. _INNER_TYPE_FANOUT —— 按 event.event.type（team.message 内层子类型）
#   2. _ROLE_FANOUT       —— 按 event.role（外层角色）
# _build_logical_targets 依次查这两张表，命中即返回；都未命中走 godview 兜底。
#
# intent 语义（三态，见 session_sharing.LogicalTarget / _build_routing_target）：
#   - godview  : 投递给 GodView 订阅者，不带 @
#   - mention  : 投递给被点名成员 + 带 @（飞书 <at>）；monitor 转发的 P2P 消息用此
#   - private  : 投递给被点名成员但不带 @；纯 teammate LLM 输出用此，不打扰人类用户
# 区分 mention/private 的关键：前者 @ 用户，后者不 @，由 _build_routing_target 按 intent 决定。


def _tgt_godview() -> dict:
    return {"intent": "godview"}


def _tgt_mention(
    member_names, *, mention_all: bool = False, speaker: str | None = None
) -> dict:
    """mention intent：投递给被点名成员并带 @（飞书 <at>）。"""
    tgt: dict = {
        "intent": "mention",
        "member_names": list(member_names),
        "speaker": speaker,
    }
    if mention_all:
        tgt["mention_all"] = True
    return tgt


def _tgt_private(member_names, *, speaker: str | None = None) -> dict:
    """private intent：投递给被点名成员但不带 @。"""
    return {
        "intent": "private",
        "member_names": list(member_names),
        "speaker": speaker,
    }


def _p2p_fanout(inner: dict) -> list[dict]:
    """P2P 消息 fan_out：godview + 收件人(mention, 带 @) + 发送方(private, 不带 @)。

    - 收件人用 mention：被 @ 提醒，飞书渲染 <at>。
    - 发送方用 private：自己发的消息不该 @ 自己（private intent 在
      ``_build_routing_target`` 里不注入 mention_member_ids），零打扰，
      仅用于发送方在自己的 /join 窗口看到自己发出的 P2P 卡片。
    - from_member 缺失时不追加 private([None])，避免把 None 当 member_name
      查 Registry 留下调试噪音（见 dispatch_to_session 的 lookup_member）。
    - from/to 落同一物理容器（飞书群、同一 ws）时，dispatch_to_session 的
      sent_containers 跨 intent 去重，先到的 intent 标记容器已发，后到跳过，
      至少显示一次，不会双发。
    """
    targets = [
        _tgt_godview(),
        _tgt_mention([inner["to_member"]], speaker=inner.get("from_member")),
    ]
    fm = inner.get("from_member")
    if fm:
        targets.append(_tgt_private([fm], speaker=fm))
    return targets


# 维度 1：按 event.event.type 分发（team.message 内层子类型）
_INNER_TYPE_FANOUT: dict[str, Any] = {
    # monitor 转发的 P2P 消息 → godview + 收件人(mention,带@) + 发送方(private,不带@)
    "team.message.p2p": _p2p_fanout,
    # 广播 → godview + mention_all
    "team.message.broadcast": lambda inner: [
        _tgt_godview(),
        _tgt_mention([], mention_all=True, speaker=inner.get("from_member")),
    ],
}

# 维度 2：按 event.role 分发（外层角色）
# teammate LLM 输出 → godview + private(该 teammate 席位，不带 @)。
# HumanAgent 需要看到自己扮演的 agent 的输出才能进行自对话；纯 agent 输出不打扰人类。
_ROLE_FANOUT: dict[str, Any] = {
    "teammate": lambda ev: [
        _tgt_godview(),
        _tgt_private([ev["member_name"]], speaker=ev["member_name"]),
    ],
}

_GODVIEW_TARGET = [_tgt_godview()]


def _build_logical_targets(event: dict) -> list[dict]:
    """所有 team 事件 → fan_out 规则（表驱动，依次查两维后兜底 godview）。

    查询顺序（命中即返回）：
      1. event.event.type ∈ _INNER_TYPE_FANOUT  —— team.message.p2p/broadcast
      2. event.role ∈ _ROLE_FANOUT              —— teammate 输出 → private
      3. 兜底 → [godview]                        —— leader 输出、team.member、team.task 等

    p2p 用 mention（带 @），teammate 输出用 private（不带 @），broadcast 用 mention_all。
    """
    # 交付终态是团队级结果，固定投递 godview；即使上游误标了 teammate
    # 角色，也不能被 private fan-out 分流到单个成员。
    if event.get("event_type") == DELIVERY_RESULT_EVENT_TYPE:
        return _GODVIEW_TARGET

    # 维度 1：team.message 内层子类型
    if event.get("event_type") == "team.message":
        inner = event.get("event", {}) or {}
        fn = _INNER_TYPE_FANOUT.get(inner.get("type", ""))
        if fn:
            return fn(inner)

    # 维度 2：外层角色
    role = str(event.get("role", "")).strip().lower()
    fn = _ROLE_FANOUT.get(role)
    if fn:
        member_name = str(event.get("member_name", "")).strip()
        if member_name:
            return fn(event)

    # 兜底：其余所有 team 消息都带 godview
    return _GODVIEW_TARGET


def _is_followup_delivery_boundary_reason(reason: str | None) -> bool:
    """Return whether follow-up delivery likely hit a runtime boundary."""
    normalized = str(reason or "")
    if normalized in {"agent_unavailable", "gate_closed", "not_active"}:
        return True
    return normalized.startswith("deliver_to_leader_failed:")


@dataclass(slots=True)
class _FollowupInteractBoundaryResult:
    """Result of delivering a follow-up across a runtime boundary."""

    success: bool
    reason: str | None
    first_request_ready: bool


async def _deliver_followup_interact_across_boundary(
    team_manager: Any,
    session_id: str,
    query: Any,
    *,
    initial_reason: str | None = None,
    timeout_sec: float = _FOLLOWUP_INTERACT_BOUNDARY_TIMEOUT_SEC,
    poll_interval_sec: float = _FOLLOWUP_INTERACT_POLL_INTERVAL_SEC,
) -> _FollowupInteractBoundaryResult:
    """Deliver a follow-up until interact succeeds or the session becomes first-run ready."""
    deadline = time.monotonic() + max(0.0, timeout_sec)
    sleep_sec = max(0.01, poll_interval_sec)
    last_reason = initial_reason
    while time.monotonic() < deadline:
        if not await _team_session_has_runtime(team_manager, session_id):
            return _FollowupInteractBoundaryResult(success=False, reason=last_reason, first_request_ready=True)
        await asyncio.sleep(sleep_sec)
        if not await _team_session_has_runtime(team_manager, session_id):
            return _FollowupInteractBoundaryResult(success=False, reason=last_reason, first_request_ready=True)
        success, reason = await team_manager.interact(session_id, query)
        if success:
            return _FollowupInteractBoundaryResult(success=True, reason=None, first_request_ready=False)
        last_reason = reason
        if not _is_followup_delivery_boundary_reason(reason):
            return _FollowupInteractBoundaryResult(success=False, reason=reason, first_request_ready=False)
    first_request_ready = not await _team_session_has_runtime(team_manager, session_id)
    return _FollowupInteractBoundaryResult(
        success=False,
        reason=last_reason,
        first_request_ready=first_request_ready,
    )


def _team_manager_has_pending_cancel(team_manager: Any, session_id: str) -> bool:
    """查询该 session 是否有 cancel 拆除在途（getattr 兜底测试 fake manager）。"""
    checker = getattr(team_manager, "has_pending_cancel", None)
    if not callable(checker):
        return False
    return bool(checker(session_id))


async def _wait_team_cancel_settled(
    team_manager: Any,
    session_id: str,
    *,
    timeout_sec: float = _FOLLOWUP_CANCEL_SETTLE_TIMEOUT_SEC,
) -> bool:
    """等待 cancel 拆除收尾；返回是否已在时限内收尾（无该方法视为已收尾）。"""
    waiter = getattr(team_manager, "wait_for_cancel_settled", None)
    if not callable(waiter):
        return True
    return bool(await waiter(session_id, timeout_sec))


def _build_team_event_chunk_meta(event: Any) -> tuple[dict | None, dict]:
    """从 team event 统一推导 (agent_ref, metadata)，供所有 team 事件产出路径调用。

    - agent_ref: 成员身份标识。前端 team.member.spawned 用 agent_ref.id 拼接
      /join team_<name>_session_<sid>，取不到会 fallback 'unknown'。
    - metadata: fan_out_targets 路由元数据，由 _build_logical_targets 产出。

    按设计（§10/§14.2.3/§13.3）agent_ref 是 server 层统一注入，不在 monitor 层加。
    非 team 事件（chat.error / processing_status / completion 等控制信号）返回
    (None, {})，不注入。
    """
    if not isinstance(event, dict):
        return None, {}
    ev_type = event.get("event_type", "")
    role = event.get("role", "")
    if role == "teammate":
        agent_ref: dict | None = {"mode": "team", "id": event.get("member_name", "teammate")}
    elif ev_type in ("team.member", "team.task"):
        # team_id 嵌套在 event.event 内层
        inner = event.get("event", {}) or {}
        agent_ref = {"mode": "team", "id": inner.get("team_id", "team")}
    elif ev_type == "team.message":
        inner = event.get("event", {}) or {}
        agent_ref = {"mode": "team", "id": inner.get("from_member", "team")}
    else:
        agent_ref = None
    fan_out = _build_logical_targets(event)
    metadata = {"fan_out_targets": fan_out} if fan_out else {}
    return agent_ref, metadata


def _follow_up_waiter_interrupt_error(terminal_state: str | None) -> dict[str, str] | None:
    """Map a session terminal state to the chat.error payload a follow-up waiter
    should emit when it exits because the team stream task was torn down.

    cancel_session_runtime / pause_session_runtime 在拆除 runtime 前写入终态
    （"cancelled" / "paused"），waiter 因此退出时按终态如实上报中断，而不是
    无条件发 is_complete 假完成。非中断退出（终态缺失/未知）返回 None，
    保持既有行为（正常 is_complete 收尾）。chat.error 携带结构化 code，
    relay-claw 侧透传为 errorCode 供前端精确识别。
    """
    if terminal_state == "cancelled":
        return {
            "event_type": "chat.error",
            "error": "任务已被手动停止，本轮未完成",
            "code": "team_cancelled",
        }
    if terminal_state == "paused":
        return {
            "event_type": "chat.error",
            "error": "任务已暂停，本轮未完成",
            "code": "team_paused",
        }
    return None


def _extract_query_directives(query: str) -> tuple[str, bool, bool]:
    """Strip all leading slash directives from the first team query.

    Returns (cleaned_query, hide_dm, debug).
    """
    query, hide_dm = _strip_directive(query, _HIDE_DM_PREFIX)
    query, debug = _strip_directive(query, _DEBUG_PREFIX)
    return query, hide_dm, debug


@dataclass(slots=True)
class _FirstTeamRequestPreparation:
    """Result of first-request preprocessing."""

    recovered_runtime: bool
    query: Any
    hide_dm: bool
    debug: bool
    error_chunks: list[AgentResponseChunk] | None = None


async def _prepare_first_team_request(
    *,
    team_manager: Any,
    session_id: str,
    channel_id: str | None,
    request_id: str,
    query: Any,
) -> _FirstTeamRequestPreparation:
    """Apply first-request preprocessing shared by cold starts and fallback starts."""
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    hide_dm = False
    debug = False

    if isinstance(query, InteractiveInput):
        wait_for_resumable = getattr(team_manager, "wait_for_resumable_runtime", None)
        restored = False
        if callable(wait_for_resumable):
            try:
                restored = bool(await wait_for_resumable(session_id))
            except Exception as exc:
                logger.warning(
                    "[TeamHelpers] waiting for resumable runtime failed: "
                    "channel_id=%s session_id=%s error=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    exc,
                )
        if restored or await _team_session_has_runtime(team_manager, session_id):
            logger.info(
                "[TeamHelpers] interactive input recovered paused team runtime: "
                "channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            return _FirstTeamRequestPreparation(
                recovered_runtime=True,
                query=query,
                hide_dm=hide_dm,
                debug=debug,
            )

        logger.warning(
            "[TeamHelpers] interactive input ignored because no active team runtime exists: "
            "channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        error_chunks = [
            AgentResponseChunk(
                request_id=request_id,
                channel_id=channel_id,
                payload=build_chat_error_event(
                    {"code": "team_runtime_inactive"},
                    "Team runtime is not active, please restart the task",
                ),
                is_complete=False,
            ),
            _team_processing_done_chunk(request_id, channel_id, session_id),
            AgentResponseChunk(
                request_id=request_id,
                channel_id=channel_id,
                payload=None,
                is_complete=True,
            ),
        ]
        return _FirstTeamRequestPreparation(
            recovered_runtime=False,
            query=query,
            hide_dm=hide_dm,
            debug=debug,
            error_chunks=error_chunks,
        )

    query, hide_dm, debug = _extract_query_directives(str(query or ""))
    if hide_dm or debug:
        logger.info(
            "[TeamHelpers] query directives captured for first team request: "
            "channel_id=%s session_id=%s hide_dm=%s debug=%s",
            _resolve_channel_id(channel_id),
            session_id,
            hide_dm,
            debug,
        )
    return _FirstTeamRequestPreparation(
        recovered_runtime=False,
        query=query,
        hide_dm=hide_dm,
        debug=debug,
    )


def sync_team_identity_metadata(
    *,
    channel_id: str | None,
    session_id: str,
    mode: str,
    ready_team_name: str,
    activation_kind: str | None,
    sessions_root: str | Path | None = None,
) -> None:
    """Persist team identity when a team runtime becomes ready."""
    metadata_kwargs: dict[str, Any] = {}
    if sessions_root is not None:
        metadata_kwargs["sessions_root"] = sessions_root
    metadata = get_session_metadata(session_id, **metadata_kwargs)
    existing_team_name = str(metadata.get("team_name") or "").strip()
    normalized_kind = str(activation_kind or "").strip()

    if existing_team_name and existing_team_name != ready_team_name:
        logger.warning(
            "[TeamHelpers] team session identity mismatch, keep existing metadata: "
            "session_id=%s existing_team_name=%s new_team_name=%s activation_kind=%s",
            session_id,
            existing_team_name,
            ready_team_name,
            normalized_kind,
        )
        return

    update_kwargs: dict[str, Any] = {
        "session_id": session_id,
        "channel_id": _resolve_channel_id(channel_id),
        "mode": mode,
        "team_name": ready_team_name,
    }
    if sessions_root is not None:
        update_kwargs["sessions_root"] = sessions_root
    update_session_metadata(**update_kwargs)


def persist_workflow_runs(
    runs: dict[str, WorkflowRunState],
    session_id: str,
    *,
    sessions_root: str | Path | None = None,
    session_budget: dict | None = None,
) -> None:
    """Persist WorkflowRunState dict (and optionally session budget) to metadata.

    ``session_budget`` MUST ride on the same read-modify-write as the runs:
    two separate persists each cache_bust-read the disk before the other's
    queued write is flushed, so the second full-file replace reverts the
    first's workflow_runs (lost update freezing the checkpoint).
    """
    from jiuwenswarm.server.runtime.session.session_metadata import (
        _coalesce_write_sessions_root,
        _read_metadata,
        _enqueue_write,
    )
    root_s = _coalesce_write_sessions_root(sessions_root)
    runs_data = {run_id: run_state.model_dump() for run_id, run_state in runs.items()}
    metadata = _read_metadata(session_id, cache_bust=True, sessions_root=root_s)
    if not metadata.get("session_id"):
        # Empty dict = brand-new session (first checkpoint may create the file).
        # Non-empty metadata without session_id = failed/partial read — skip so
        # a full-file replace cannot wipe title / other fields.
        if metadata:
            logger.warning(
                "[TeamHelpers] skipping workflow_runs persist: failed to read "
                "session metadata (session_id=%s)",
                session_id,
            )
            return
        metadata = {"session_id": session_id}
    metadata[_WORKFLOW_RUNS_STATE_KEY] = runs_data
    if session_budget is not None:
        metadata[_SESSION_BUDGET_STATE_KEY] = session_budget
    # Synchronous: end-of-turn metadata sync reads disk and replaces the whole
    # file, so a checkpoint still sitting in the async queue is rolled back.
    _enqueue_write(session_id, metadata, sync_write=True, sessions_root=root_s)


def restore_workflow_runs(
    session_id: str,
    *,
    sessions_root: str | Path | None = None,
) -> dict[str, WorkflowRunState] | None:
    """Restore WorkflowRunState dict from session metadata."""
    from jiuwenswarm.server.runtime.session.session_metadata import (
        _coalesce_write_sessions_root,
        _read_metadata,
    )
    root_s = _coalesce_write_sessions_root(sessions_root)
    metadata = _read_metadata(session_id, cache_bust=True, sessions_root=root_s)
    runs_data = metadata.get(_WORKFLOW_RUNS_STATE_KEY)
    if not runs_data:
        return None
    return {
        run_id: WorkflowRunState.model_validate(run_data)
        for run_id, run_data in runs_data.items()
    }


def _resolve_channel_id(channel_id: str | None) -> str:
    return str(channel_id or "default").strip() or "default"


def _resolve_request_language(request: Any) -> str:
    metadata = getattr(request, "metadata", None)
    params = getattr(request, "params", None)
    sources = []
    if isinstance(metadata, dict):
        sources.append(metadata)
    if isinstance(params, dict):
        sources.append(params)

    for source in sources:
        for key in ("language", "preferred_language", "preferred_response_language"):
            value = source.get(key)
            if value:
                return str(value).strip().lower() or "zh"
    return "zh"


def _safe_query_preview(query: Any, limit: int = DEFAULT_PREVIEW_MAX_CHARS) -> str:
    return preview_text(query, limit)


def _note_team_permission_resume_landing(query: Any, landed: bool) -> None:
    """Record whether a Team InteractiveInput resume reached the runtime."""
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
    from jiuwenswarm.server.runtime.session.permission_response_ledger import (
        mark_team_permission_resume_landed,
    )

    if not isinstance(query, InteractiveInput):
        return
    mark_team_permission_resume_landed(bool(landed))


# Parsed event types that carry text produced by a model, as opposed to the
# framework control events (team.runtime_ready, tool.use, ...) that also travel
# on the same stream.
_MODEL_OUTPUT_EVENT_TYPES = frozenset({"chat.delta", "chat.final", "chat.reasoning"})


def _normalize_team_query(query: Any, *, channel_id: str | None, language: str) -> Any:
    from jiuwenswarm.server.runtime.a2ui.integration import build_user_prompt_if_a2ui_event

    a2ui_prompt = build_user_prompt_if_a2ui_event(
        query,
        channel=_resolve_channel_id(channel_id),
        language=language,
    )
    if a2ui_prompt is not None:
        return a2ui_prompt
    return query


# ── Trusted explicit Skill selection ───────────────────────────────────────
#
# A protected delivery run is only enabled when the request entry
# explicitly selects a Skill for *this* round. Ordinary requests carry no such
# field: ``inputs`` handed to the native team runner stays byte-for-byte
# ``{"query": ...}``, so the default chain is unchanged.

EXPLICIT_SKILLS_FIELD = "explicit_skills"
_EXPLICIT_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def normalize_explicit_skills(value: Any) -> tuple[str, ...]:
    """Normalize an explicit Skill selection into a validated name tuple.

    Only well-formed Skill names are accepted; anything else is dropped rather
    than guessed at. Returns an empty tuple when nothing valid remains, which
    keeps the caller on the native (unprotected) path.
    """
    if isinstance(value, str):
        raw_items: Sequence[Any] = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        raw_items = tuple(value)
    else:
        return ()
    skills: list[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or not _EXPLICIT_SKILL_NAME_RE.fullmatch(name):
            continue
        if name not in skills:
            skills.append(name)
    return tuple(skills)


def resolve_explicit_skills(
    request: Any,
    inputs: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Accept only the slash-equivalent delivery choice from request metadata.

    E2A channel context can originate at the client. This selection grants no
    permissions. Other skills require the explicit server call argument.
    """
    metadata = getattr(request, "metadata", None)
    if isinstance(metadata, Mapping):
        skills = normalize_explicit_skills(metadata.get(EXPLICIT_SKILLS_FIELD))
        if "deliberative-delivery" in skills:
            return ("deliberative-delivery",)
    return ()


# ── Protected delivery result transport ────────────────────────────────────
#
# Verification outcomes are delivered over the existing team event/reply
# carrier (``AgentResponseChunk`` -> ``team.delivery_result``). Nothing here is
# executed on the ordinary request path, and no new side effect is introduced
# unless a protected task explicitly hands in a result.

DELIVERY_RESULT_EVENT_TYPE = "team.delivery_result"
DELIVERY_RESULT_OUTCOMES = frozenset(
    {
        "published",
        "partial_preserved",
        "unverified_preserved",
        "rejected_unsafe",
    }
)

# Fields that only appear on a delivery record. Requiring one of them (in
# addition to a recognised outcome) keeps ordinary stream chunks such as
# ``{"status": "completed"}`` from being mistaken for a delivery result.
_DELIVERY_RESULT_RECORD_FIELDS = (
    "published_paths",
    "preserved_path",
    "safe_candidate_path",
    "candidate_path",
    "blocking_reasons",
    "missing_required",
    "failed_checks",
    "missing_items",
    "candidate_digest",
)


def _delivery_outcome_value(record: Any) -> str:
    if isinstance(record, Mapping):
        value = record.get("outcome", record.get("status"))
    else:
        value = getattr(record, "outcome", None) or getattr(record, "status", None)
    return str(value or "").strip().lower()


def _delivery_record_has_field(record: Any, field: str) -> bool:
    if isinstance(record, Mapping):
        return field in record
    return hasattr(record, field)


def _looks_like_delivery_record(record: Any) -> bool:
    """Return True when *record* carries a valid outcome plus delivery evidence."""
    if record is None or isinstance(record, (str, bytes, int, float, bool)):
        return False
    if _delivery_outcome_value(record) not in DELIVERY_RESULT_OUTCOMES:
        return False
    return any(
        _delivery_record_has_field(record, field)
        for field in _DELIVERY_RESULT_RECORD_FIELDS
    )


def _nested_delivery_record(container: Any) -> Any | None:
    """Pick the delivery record nested in an event block, if any."""
    if isinstance(container, Mapping):
        for key in ("delivery", "result", "data"):
            nested = container.get(key)
            if _looks_like_delivery_record(nested):
                return nested
        return container if _looks_like_delivery_record(container) else None
    for key in ("delivery", "result", "data"):
        nested = getattr(container, key, None)
        if _looks_like_delivery_record(nested):
            return nested
    return container if _looks_like_delivery_record(container) else None


def _has_delivery_marker(block: Any) -> bool:
    """Return True when *block* explicitly declares the delivery event type."""
    if isinstance(block, Mapping):
        marker = block.get("event_type")
        if marker is None:
            marker = block.get("type")
    else:
        marker = getattr(block, "event_type", None)
        if marker is None:
            marker = getattr(block, "type", None)
    return str(marker or "").strip() == DELIVERY_RESULT_EVENT_TYPE


def _extract_delivery_result(chunk: Any) -> Any | None:
    """Return the delivery record carried by *chunk*, or None.

    Accepted carriers: an explicit ``team.delivery_result`` event block (top
    level or wrapped in ``payload``), a ``DeliveryOutcome``-like object, or a
    raw status record. An explicit marker without a parseable record is still
    returned as-is so :func:`format_delivery_result` can reject the bad
    outcome instead of the stream silently dropping it.
    """
    if chunk is None:
        return None
    payload = chunk.get("payload") if isinstance(chunk, Mapping) else getattr(chunk, "payload", None)
    explicit = _has_delivery_marker(chunk) or _has_delivery_marker(payload)

    if isinstance(payload, Mapping):
        record = _nested_delivery_record(payload)
        if record is not None:
            return record
        if explicit:
            return payload
    elif payload is not None and not isinstance(payload, (str, bytes, int, float, bool)):
        record = _nested_delivery_record(payload)
        if record is not None:
            return record
        if explicit and getattr(payload, "__dict__", None):
            return payload

    record = _nested_delivery_record(chunk)
    if record is not None:
        return record
    return chunk if explicit else None


def _is_delivery_result_chunk(chunk: Any) -> bool:
    """Return whether *chunk* carries a protected-task delivery result."""
    try:
        return _extract_delivery_result(chunk) is not None
    except Exception:  # noqa: BLE001 - detection must never break the stream
        return False


def _delivery_field(result: Any, *keys: str) -> Any:
    if isinstance(result, Mapping):
        for key in keys:
            value = result.get(key)
            if value is not None:
                return value
        return None
    for key in keys:
        value = getattr(result, key, None)
        if value is not None:
            return value
    return None


def _delivery_string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items: Sequence[Any] = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = tuple(value)
    else:
        return []
    result: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


def format_delivery_result(
    result: Any,
    *,
    session_id: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Format a protected-task delivery result for the team event carrier.

    ``result`` may be a mapping or an object. Accepted shapes cover both the
    team-side verification result (``safe_candidate_path`` / ``missing_items``
    / ``failed_checks``) and the ``agent-core`` delivery records
    (``DeliveryOutcome`` / ``TaskOpResult.data``): ``status`` or ``outcome``,
    ``preserved_path``, ``published_paths``, ``missing_required`` and
    ``blocking_reasons``. The outcome must be one of
    :data:`DELIVERY_RESULT_OUTCOMES`; an unknown outcome is a programming
    error and raises :class:`ValueError` rather than silently reporting a
    delivery as successful.
    """
    outcome = str(_delivery_field(result, "outcome", "status") or "").strip().lower()
    if outcome not in DELIVERY_RESULT_OUTCOMES:
        raise ValueError(
            f"invalid delivery outcome: {outcome!r}; "
            f"expected one of {sorted(DELIVERY_RESULT_OUTCOMES)}"
        )
    safe_candidate_path = _delivery_field(
        result, "safe_candidate_path", "candidate_path", "preserved_path"
    )
    if safe_candidate_path is not None:
        safe_candidate_path = str(safe_candidate_path)
    missing_items = _delivery_string_list(
        _delivery_field(result, "missing_items", "missing", "missing_required")
    )
    failed_checks = _delivery_string_list(
        _delivery_field(result, "failed_checks", "failed", "blocking_reasons")
    )
    published_paths = _delivery_string_list(
        _delivery_field(result, "published_paths", "published")
    )
    detail = _delivery_field(result, "detail", "reason")
    if detail is not None:
        detail = str(detail)

    summary_parts = [f"outcome={outcome}"]
    if missing_items:
        summary_parts.append("missing=" + ", ".join(missing_items))
    if failed_checks:
        summary_parts.append("failed_checks=" + ", ".join(failed_checks))

    delivery: dict[str, Any] = {
        "outcome": outcome,
        "safe_candidate_path": safe_candidate_path,
        "published_paths": published_paths,
        "missing_items": missing_items,
        "failed_checks": failed_checks,
        "detail": detail,
        "summary": "; ".join(summary_parts),
    }
    event: dict[str, Any] = {
        "event_type": DELIVERY_RESULT_EVENT_TYPE,
        "delivery": delivery,
    }
    for key in ("task_id", "review_round", "candidate_digest", "contract_version", "validator_version"):
        value = _delivery_field(result, key)
        if value is not None:
            delivery[key] = value
    if session_id:
        event["session_id"] = session_id
    if request_id:
        event["rid"] = request_id
    return event


def build_delivery_result_chunk(
    result: Any,
    *,
    request_id: str,
    channel_id: str | None = None,
    session_id: str | None = None,
) -> AgentResponseChunk:
    """Wrap a formatted delivery result in the existing team reply carrier."""
    event = format_delivery_result(
        result, session_id=session_id, request_id=request_id
    )
    return AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload=event,
        is_complete=False,
    )


def is_team_control_continuation(request: Any, query: Any) -> bool:
    """判断请求是否为 team 模式控制续接（仅向存活 runtime 投递中断答案）。

    ask_user / permission 卡片的作答以新的 chat.send 到达：query 已被
    _build_inputs 归一为 InteractiveInput，真实投递动作是 team_manager.interact()。
    此类请求自身不执行任何工具，必须沿用被中断原始请求持有的 request-scoped
    OfficeClaw MCP 注册；若在此再注册，会阻塞在原始请求释放的 MCP 生命周期
    锁上（原始请求正等待这份答案，形成死锁）。
    """
    params = request.params if isinstance(getattr(request, "params", None), dict) else {}
    if params.get("mode", "agent") not in ("team", "team.plan", "code.team"):
        return False
    if params.get("source") not in {"permission_interrupt", "ask_user_interrupt"}:
        return False
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    return isinstance(query, InteractiveInput)


async def get_team_stopping_error(request: Any, query: Any) -> dict[str, str] | None:
    """Reject ordinary team sends before request-scoped tool registration can wait."""
    params = request.params if isinstance(getattr(request, "params", None), dict) else {}
    if params.get("mode", "agent") not in ("team", "team.plan", "code.team"):
        return None
    if is_team_control_continuation(request, query):
        return None
    manager = get_team_manager(request.channel_id)
    session_id = request.session_id or "default"
    if _team_manager_has_pending_cancel(manager, session_id) or await manager.is_runtime_stopping(session_id):
        return {"event_type": "chat.error", "code": "team_stopping", "error": _INTERACT_REASON_ERROR_MAP["stopping"]}
    return None


async def _team_session_has_runtime(team_manager: TeamManager, session_id: str) -> bool:
    # Keep ordinary team first-request detection scoped to claw-local
    # live markers only. Resumable Runner-pool entries are reserved for
    # InteractiveInput recovery and must not make a fresh text request
    # look like a follow-up after the previous round has ended.
    return (
        team_manager.is_runtime_active(session_id)
        or team_manager.is_runtime_pending(session_id)
        or bool(team_manager.has_stream_task(session_id))
    )


async def query_team_human_members_for_join(
    session_id: str, team_name: str,
) -> list[dict[str, Any]]:
    """直查 team.db 取该 team 的全部成员（未 role 过滤，交调用方过滤）。

    纯查询：session_id↔team_name 一致性校验与对外文案均由 gateway 拼，
    本函数只查不判。team_name 空、DB miss、DB 异常一律返回空 list。
    session_id 仅用于日志排查，不参与查询。
    """
    if not team_name:
        return []
    try:
        members = await TeamMonitorHandler.get_member_list_from_db(team_name)
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] query_team_human_members_for_join db query failed: "
            "session=%s team=%s error=%s", session_id, team_name, exc,
        )
        return []
    return members or []


async def _current_pool_team_agent(team_name: str) -> Any | None:
    """Return the TeamAgent currently owned by Runner for ``team_name``."""
    try:
        from jiuwenswarm.agents.harness.team.team_manager import (
            _runner_team_runtime_manager,
        )

        runtime_mgr = _runner_team_runtime_manager(_get_global_team_runner())
        entry = await runtime_mgr.pool.get(team_name)
        return getattr(entry, "agent", None) if entry is not None else None
    except Exception:
        logger.debug(
            "[TeamHelpers] resolve pool team agent failed: team_name=%s",
            team_name,
            exc_info=True,
        )
        return None


async def ensure_monitor_handlers_for_active_runtime(
    channel_id: str | None,
    session_id: str,
    team_name: str,
    *,
    options: TeamMonitorAttachOptions | None = None,
) -> None:
    """Attach TeamMonitorHandler and optionally WorkflowMonitorHandler for the active runtime.

    Both handlers obtain their own TeamMonitor from Runner (independent listeners on
    team_agent). WorkflowMonitorHandler is only created when enable_swarmflow is True.
    """
    opts = options or TeamMonitorAttachOptions()
    hide_dm = opts.hide_dm
    enable_swarmflow = opts.enable_swarmflow
    sessions_root = opts.sessions_root
    tm = get_team_manager(channel_id)

    # --- TeamMonitorHandler ---
    existing_monitor = tm.get_monitor(session_id)
    if existing_monitor is not None and existing_monitor.is_running:
        bound_agent = getattr(
            getattr(existing_monitor, "_monitor", None),
            "_team_agent",
            None,
        )
        current_agent = await _current_pool_team_agent(team_name)
        if (
            bound_agent is not None
            and current_agent is not None
            and bound_agent is not current_agent
        ):
            logger.info(
                "[TeamHelpers] monitor bound to a replaced TeamAgent; rebinding: "
                "channel_id=%s session_id=%s team_name=%s",
                _resolve_channel_id(channel_id),
                session_id,
                team_name,
            )
            try:
                await existing_monitor.stop()
            except Exception:
                logger.debug(
                    "[TeamHelpers] stale monitor stop failed: session_id=%s",
                    session_id,
                    exc_info=True,
                )
            tm.pop_monitor(session_id)
            existing_monitor = None
    if existing_monitor is None or not existing_monitor.is_running:
        # create_monitor inside Runner.get_agent_team_monitor freezes the
        # current contextvar session_id into the TeamMonitor (self._session_id).
        # runtime_ready fires before the leader's bind_session, so the
        # contextvar is empty here; bind the explicit session_id so the
        # monitor does not hash an empty session id and target non-existent
        # per-session tables (team_task_<hash> / team_message_<hash>).
        token = set_session_id(session_id)
        try:
            monitor = await Runner.get_agent_team_monitor(
                team_name=team_name,
                session_id=session_id,
                hide_dm=hide_dm,
            )
        finally:
            reset_session_id(token)
        if monitor is None:
            logger.warning(
                "[TeamHelpers] active team monitor unavailable: channel_id=%s session_id=%s team_name=%s",
                _resolve_channel_id(channel_id),
                session_id,
                team_name,
            )
        else:
            monitor_handler = TeamMonitorHandler(monitor, session_id)
            try:
                await monitor_handler.start()
                tm.register_monitor(session_id, monitor_handler)
                logger.info(
                    "[TeamHelpers] Monitor started: channel_id=%s session_id=%s team_name=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    team_name,
                )
                if monitor_handler.is_running:
                    asyncio.create_task(
                        _consume_monitor_events(channel_id, session_id, monitor_handler)
                    )
            except Exception as exc:
                logger.warning("[TeamHelpers] Monitor start failed: %s", exc)

    # --- WorkflowMonitorHandler (only when swarmflow is enabled) ---
    if not enable_swarmflow:
        return

    existing_wf = tm.get_workflow_handler(session_id)
    if existing_wf is not None and existing_wf.is_running:
        return

    # Build initial_runs: merge in-memory runs from a stopped handler with
    # disk-restored runs. In-memory data is more up-to-date (may contain
    # events not yet persisted), so it takes priority over disk data.
    initial_runs: dict[str, WorkflowRunState] | None = None
    # Carry team.task/team.member dedup across remount so resume replay does
    # not re-broadcast already-emitted phase/agent edges.
    prior_seen_phase: dict[str, str] = {}
    prior_seen_agent: dict[str, str] = {}
    prior_spawned_members: set[str] = set()
    if existing_wf is not None:
        # Stopped handler still holds _runs in memory — prefer these
        initial_runs = existing_wf.get_run_states()
        prior_seen_phase = dict(getattr(existing_wf, "seen_phase", {}) or {})
        prior_seen_agent = dict(getattr(existing_wf, "seen_agent", {}) or {})
        prior_spawned_members = set(getattr(existing_wf, "spawned_members", set()) or ())
        # Merge disk-restored runs for any IDs not present in memory
        restored_from_disk = restore_workflow_runs(
            session_id,
            sessions_root=sessions_root,
        )
        if restored_from_disk:
            for run_id, run_state in restored_from_disk.items():
                if run_id not in initial_runs:
                    initial_runs[run_id] = run_state
        # Clean up the stale handler reference
        tm.pop_workflow_handler(session_id)
    else:
        # No in-memory handler — restore from disk only
        initial_runs = restore_workflow_runs(
            session_id,
            sessions_root=sessions_root,
        )

    # Bind the explicit session_id so create_monitor freezes the real id
    # instead of an empty contextvar (same rationale as the TeamMonitor
    # path above).
    wf_token = set_session_id(session_id)
    try:
        wf_monitor = await Runner.get_agent_team_monitor(
            team_name=team_name,
            session_id=session_id,
        )
    finally:
        reset_session_id(wf_token)
    if wf_monitor is None:
        logger.warning(
            "[TeamHelpers] workflow monitor unavailable: channel_id=%s session_id=%s team_name=%s",
            _resolve_channel_id(channel_id),
            session_id,
            team_name,
        )
        return

    wf_handler = WorkflowMonitorHandler(
        monitor=wf_monitor,
        session_id=session_id,
        channel_id=channel_id,
        initial_runs=initial_runs,
        sessions_root=sessions_root,
    )
    wf_handler.seen_phase = prior_seen_phase
    wf_handler.seen_agent = prior_seen_agent
    wf_handler.spawned_members = prior_spawned_members
    try:
        await wf_handler.start()
        tm.register_workflow_handler(session_id, wf_handler)
        logger.info(
            "[TeamHelpers] WorkflowMonitorHandler started: channel_id=%s session_id=%s team_name=%s",
            _resolve_channel_id(channel_id),
            session_id,
            team_name,
        )
        if wf_handler.is_running:
            asyncio.create_task(
                _consume_workflow_events(channel_id, session_id, wf_handler),
                name=f"workflow_events_{_resolve_channel_id(channel_id)}_{session_id}",
            )
    except Exception as exc:
        logger.warning("[TeamHelpers] WorkflowMonitorHandler start failed: %s", exc)


def _is_cron_request_id(request_id: str) -> bool:
    return str(request_id or "").startswith("cron-")


async def _wait_for_cron_team_round_events(
    *,
    request_queue: asyncio.Queue,
    round_state: dict[str, Any],
    request_id: str,
    channel_id: str | None,
    session_id: str,
) -> AsyncIterator[dict[str, Any]]:
    """Yield team events until cron round completion signals align across modes."""
    while True:
        try:
            event = await asyncio.wait_for(request_queue.get(), timeout=0.1)
        except asyncio.TimeoutError:
            if cron_team_round_should_end(round_state):
                break
            # Fallback: if the underlying team stream task has ended, no more
            # events will arrive.  Break so the agent stream can finalise and
            # the cron scheduler stops receiving keepalive chunks (avoids the
            # 20-minute timeout when completion events were never produced).
            try:
                tm = get_team_manager(channel_id)
                if not tm.has_stream_task(session_id):
                    logger.info(
                        "[TeamHelpers] cron team round ending: stream task gone "
                        "channel_id=%s session_id=%s request_id=%s "
                        "workflow_completed=%s leader_final_seen=%s "
                        "team_round_completed=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        request_id,
                        round_state.get("workflow_completed"),
                        round_state.get("leader_final_seen"),
                        round_state.get("team_round_completed"),
                    )
                    break
            except Exception as exc:
                logger.warning(
                    "[TeamHelpers] cron team stream-task check failed: "
                    "channel_id=%s session_id=%s request_id=%s error=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    request_id,
                    exc,
                )
            continue
        if not isinstance(event, dict):
            continue
        yield event
        apply_cron_team_round_event(round_state, event)
        if cron_team_round_should_end(round_state):
            if _cron_solo_harness_end_pending(round_state):
                for grace_event in await _drain_cron_delegation_grace_events(
                    request_queue=request_queue,
                    round_state=round_state,
                ):
                    yield grace_event
                if not cron_team_round_should_end(round_state):
                    continue
            logger.info(
                "[TeamHelpers] cron team round complete: channel_id=%s request_id=%s "
                "workflow_completed=%s leader_final_seen=%s team_round_completed=%s "
                "open_tasks=%s active_members=%s",
                _resolve_channel_id(channel_id),
                request_id,
                round_state.get("workflow_completed"),
                round_state.get("leader_final_seen"),
                round_state.get("team_round_completed"),
                len(round_state.get("open_team_tasks") or {}),
                len(round_state.get("active_team_members") or {}),
            )
            break


_CRON_DELEGATION_GRACE_SECONDS = 2.0


async def _finish_cron_team_stream_after_delegation_grace(
    channel_id: str | None,
    session_id: str,
    round_id: Any,
) -> None:
    """Wait briefly after a solo harness final before ending the cron team stream."""
    await asyncio.sleep(_CRON_DELEGATION_GRACE_SECONDS)
    resolved_channel_id = _resolve_channel_id(channel_id)
    completion = get_team_manager(channel_id).get_cron_completion(session_id)
    if completion is None:
        return
    if completion.get("tasks_ever_created"):
        completion["finish_scheduled"] = False
        return
    if not cron_team_round_should_end(completion):
        completion["finish_scheduled"] = False
        return
    await _finish_cron_team_stream_after_round(channel_id, session_id, round_id)


async def _finish_cron_team_stream_after_round(
    channel_id: str | None,
    session_id: str,
    round_id: Any,
) -> None:
    """Cancel the background team stream once cron SwarmFlow + leader report are done."""
    resolved_channel_id = _resolve_channel_id(channel_id)
    team_manager = get_team_manager(channel_id)
    try:
        stream_task = team_manager.pop_stream_task(session_id)
        if stream_task is not None and not stream_task.done():
            stream_task.cancel()
            try:
                await stream_task
            except asyncio.CancelledError:
                pass
        _broadcast_event(
            channel_id,
            session_id,
            {
                "event_type": "chat.processing_status",
                "session_id": session_id,
                "rid": round_id,
                "is_processing": False,
                "is_complete": True,
            },
        )
        logger.info(
            "[TeamHelpers] cron team stream finished early: channel_id=%s session_id=%s",
            resolved_channel_id,
            session_id,
        )
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] cron team stream finish failed: channel_id=%s session_id=%s error=%s",
            resolved_channel_id,
            session_id,
            exc,
        )
    finally:
        team_manager.pop_cron_completion(session_id)


def _try_finish_cron_team_stream(
    channel_id: str | None,
    session_id: str,
    event: dict[str, Any],
) -> None:
    """End persistent team streams for cron once workflow completes and leader reports."""
    team_manager = get_team_manager(channel_id)
    waiters = team_manager.get_waiters(session_id)
    if not any(_is_cron_request_id(request_id) for request_id, _ in waiters):
        return

    completion = team_manager.setdefault_cron_completion(
        session_id,
        {
            **new_cron_team_round_state(),
            "round_id": None,
            "finish_scheduled": False,
        },
    )
    apply_cron_team_round_event(completion, event)
    if isinstance(event, dict) and str(event.get("event_type") or "").strip() == "chat.final":
        completion["round_id"] = event.get("rid")

    if cron_team_round_should_end(completion) and not completion.get("finish_scheduled"):
        completion["finish_scheduled"] = True
        round_id = completion.get("round_id")
        if _cron_solo_harness_end_pending(completion):
            asyncio.create_task(
                _finish_cron_team_stream_after_delegation_grace(
                    channel_id,
                    session_id,
                    round_id,
                ),
                name=f"cron-team-grace-{session_id}",
            )
            return
        asyncio.create_task(
            _finish_cron_team_stream_after_round(
                channel_id,
                session_id,
                round_id,
            ),
            name=f"cron-team-finish-{session_id}",
        )


_TEAM_BUILDING_EVENT_TYPES = frozenset({
    "team.member", "team.task", "workflow.updated",
})


# 团队推理/正文按时间片合并后再广播。100 毫秒仍像流式；
# 心跳靠帧数下降和发送缓冲让路，不必收成 1 秒一帧。
# 技能加速当前是 3 秒，子代理镜像是 0.3 秒或 200 字。
_TEAM_DELTA_FLUSH_SECONDS = 0.1
_TEAM_DELTA_EVENT_TYPES = frozenset({"chat.delta", "chat.reasoning"})
_TEAM_DELTA_TERMINAL_EVENTS = frozenset({
    "chat.final",
    "chat.error",
    "chat.processing_status",
})


class _TeamDeltaBucket:
    """同一说话人、同一事件类型上尚未发出的增量。"""

    __slots__ = ("template", "parts", "since")

    def __init__(self, template: dict[str, Any], now: float) -> None:
        self.template = template
        self.parts: list[str] = []
        self.since = now


class _TeamDeltaCoalescer:
    """把团队流里的小增量拼成较少的帧，腾出连接给心跳。"""

    def __init__(self) -> None:
        self._buckets: dict[tuple[str, str, str, str], _TeamDeltaBucket] = {}

    @staticmethod
    def _bucket_key(event: dict[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(event.get("role") or ""),
            str(event.get("member_name") or ""),
            str(event.get("event_type") or ""),
            str(event.get("stream_source_id") or ""),
        )

    @staticmethod
    def _text(event: dict[str, Any]) -> str:
        content = event.get("content")
        if isinstance(content, str):
            return content
        return ""

    async def submit(
        self,
        channel_id: str | None,
        session_id: str,
        event: dict[str, Any],
    ) -> None:
        """缓冲增量；其它事件先把该说话人的增量发出，再原样广播。"""
        kind = str(event.get("event_type") or "")
        now = time.monotonic()
        if kind not in _TEAM_DELTA_EVENT_TYPES:
            if kind in _TEAM_DELTA_TERMINAL_EVENTS:
                await self.flush_all(channel_id, session_id)
            else:
                self._flush_expired(channel_id, session_id, now)
                await self._flush_speaker(channel_id, session_id, event)
            _broadcast_event(channel_id, session_id, event)
            return
        text = self._text(event)
        if not text:
            return
        key = self._bucket_key(event)
        self._flush_other_kind(channel_id, session_id, key)
        self._flush_expired(channel_id, session_id, now, except_key=key)
        bucket = self._buckets.get(key)
        if bucket is None:
            _broadcast_event(channel_id, session_id, event)
            self._buckets[key] = _TeamDeltaBucket(dict(event), now)
            return
        bucket.parts.append(text)
        if now - bucket.since >= _TEAM_DELTA_FLUSH_SECONDS:
            self._flush_key(channel_id, session_id, key)

    async def flush_all(self, channel_id: str | None, session_id: str) -> None:
        """发出所有还攒着的增量。"""
        for key in list(self._buckets):
            self._flush_key(channel_id, session_id, key)

    async def _flush_speaker(
        self,
        channel_id: str | None,
        session_id: str,
        event: dict[str, Any],
    ) -> None:
        role = str(event.get("role") or "")
        member = str(event.get("member_name") or "")
        keys = [key for key in self._buckets if key[0] == role and key[1] == member]
        for key in keys:
            self._flush_key(channel_id, session_id, key)

    def _flush_other_kind(
        self,
        channel_id: str | None,
        session_id: str,
        key: tuple[str, str, str, str],
    ) -> None:
        """同一说话人、同一来源的另一种增量先发出，避免正文插到思考前面。"""
        for other in list(self._buckets):
            if other == key or not _same_team_speaker(key, other):
                continue
            self._flush_key(channel_id, session_id, other)

    def _flush_expired(
        self,
        channel_id: str | None,
        session_id: str,
        now: float,
        except_key: tuple[str, str, str, str] | None = None,
    ) -> None:
        """发出其它说话人已经超过时间片的增量，避免尾部一直等到终态。"""
        for key in list(self._buckets):
            if key == except_key:
                continue
            bucket = self._buckets.get(key)
            if bucket is None or not bucket.parts:
                continue
            if now - bucket.since >= _TEAM_DELTA_FLUSH_SECONDS:
                self._flush_key(channel_id, session_id, key)

    def _flush_key(
        self,
        channel_id: str | None,
        session_id: str,
        key: tuple[str, str, str, str],
    ) -> None:
        bucket = self._buckets.get(key)
        if bucket is None or not bucket.parts:
            return
        merged = dict(bucket.template)
        merged["content"] = "".join(bucket.parts)
        bucket.parts = []
        bucket.since = time.monotonic()
        _broadcast_event(channel_id, session_id, merged)


def _same_team_speaker(
    key: tuple[str, str, str, str],
    other: tuple[str, str, str, str],
) -> bool:
    """key 是 (role, member_name, event_type, stream_source_id)。"""
    return (key[0], key[1], key[3]) == (other[0], other[1], other[3])


def _broadcast_event(
    channel_id: str | None, session_id: str, event: dict[str, Any]
) -> None:
    """Broadcast an event to all request queues waiting on the same session.

    ``team.error`` is remapped to ``chat.error`` here so the frontend receives a
    single unified error event type.  This is the **only** write path into the
    request queues (``TeamManager.broadcast_event`` is called nowhere else), so
    consumers never observe ``team.error`` — do not add checks for it downstream.
    """
    tm = get_team_manager(channel_id)
    if event and event.get("event_type") == 'team.error':
        event.update({"event_type": "chat.error"})
        if not str(event.get("code") or "").strip():
            event["code"] = "team_member_error"
    tm.broadcast_event(session_id, event)
    # Track team-building events so chat.final can be gated correctly.
    if (not tm.has_seen_team_events(session_id)) and event.get("event_type") in _TEAM_BUILDING_EVENT_TYPES:
        tm.mark_seen_team_events(session_id)
    _try_finish_cron_team_stream(channel_id, session_id, event)


def _approval_chunk_from_event(evt: Any) -> dict[str, Any] | None:
    parsed = parse_stream_chunk(evt)
    if not isinstance(parsed, dict) or parsed.get("event_type") != "chat.ask_user_question":
        return None
    request_id = parsed.get("request_id")
    questions = parsed.get("questions")
    if not isinstance(request_id, str) or not request_id.strip():
        return None
    if not isinstance(questions, list) or not questions:
        return None
    return parsed


async def _broadcast_team_state_snapshot(
    channel_id: str | None,
    session_id: str,
    *,
    stream_task: asyncio.Task | None = None,
) -> None:
    """Broadcast a snapshot of all member and task states.

    Called before ``team.completed`` so the frontend receives the final
    state (e.g. members transitioning from "busy" to "ready") even when
    the monitor events arrive after the has_stream_task loop exits.

    Each snapshot event is also persisted via ``_persist_team_history_event``,
    mirroring the behaviour of ``_consume_monitor_events``.
    """
    try:
        team_manager = get_team_manager(channel_id)
        monitor_handler = team_manager.get_monitor_handler(session_id)
        if monitor_handler is None:
            return
        snapshot = await monitor_handler.get_team_snapshot()
        if snapshot is None:
            return
        team_id = snapshot.get("team_id", "")
        # D13.1: 取内核依赖边,每个 task 快照 event 带 depends_on(下游 task_id → 上游列表),
        # 与 tasks 一体 push 给 relay(transform relayclaw-event-transform.ts:895 读 depends_on
        # → onTask 设 dependsOn → build() tasks[].dependsOn + edges)。让续跑/历史轮 panorama
        # 稳定显示 DAG 箭头,不依赖 D4 异步 fetchTeamTaskDependencies。team_name 用
        # get_active_team_name(:2562 team.runtime_ready 时 team 必 active);None/异常→空 edges。
        team_name = team_manager.get_active_team_name(session_id) or ""
        deps_by_task: dict[str, list[str]] = {}
        if team_name:
            try:
                dep_edges = await monitor_handler.get_team_dependencies_from_db(
                    session_id, team_name
                ) or []
                for e in dep_edges:
                    deps_by_task.setdefault(str(e.get("task_id", "")), []).append(
                        str(e.get("depends_on_task_id", ""))
                    )
            except Exception:
                logger.debug(
                    "[TeamHelpers] get_team_dependencies_from_db failed in snapshot: session_id=%s",
                    session_id,
                    exc_info=True,
                )

        if stream_task is not None and not team_manager.owns_stream_task(session_id, stream_task):
            return
        # Broadcast member status snapshot
        for m in snapshot.get("members", []):
            event = {
                "event_type": "team.member",
                "session_id": session_id,
                "event": {
                    "type": "team.member.status_changed",
                    "team_id": team_id,
                    "member_id": m["member_id"],
                    "new_status": m["status"],
                },
            }
            _persist_team_history_event(channel_id, session_id, event)
            _broadcast_event(channel_id, session_id, event)

        # Broadcast task status snapshot
        for t in snapshot.get("tasks", []):
            delivery = await _read_delivery_snapshot(team_id, session_id, t["task_id"])
            if stream_task is not None and not team_manager.owns_stream_task(session_id, stream_task):
                return
            event = {
                "event_type": "team.task",
                "session_id": session_id,
                "event": {
                    "type": "team.task.status_snapshot",
                    **({"delivery": delivery} if delivery else {}),
                    "team_id": team_id,
                    "task_id": t["task_id"],
                    "status": t["status"],
                    "assignee": t.get("assignee"),
                    "title": t.get("title"),
                    "content": t.get("content"),
                    "title_truncated": t.get("title_truncated"),
                    "title_original_size": t.get("title_original_size"),
                    "content_truncated": t.get("content_truncated"),
                    "content_original_size": t.get("content_original_size"),
                    "depends_on": deps_by_task.get(t["task_id"], []),
                },
            }
            _persist_team_history_event(channel_id, session_id, event)
            _broadcast_event(channel_id, session_id, event)
    except Exception:
        logger.debug(
            "[TeamHelpers] failed to broadcast team state snapshot: session_id=%s",
            session_id,
        )


def _approval_result_from_event_or_items(
    *,
    skill_name: str,
    event: Any,
    items: list[Any],
    no_changes_output: str,
    invalid_output: str,
) -> dict[str, Any]:
    approval_chunk = _approval_chunk_from_event(event)
    if approval_chunk is not None:
        questions = approval_chunk.get("questions", [])
        return {
            "output": f"Skill '{skill_name}' 演进请求已生成，请在审批弹框中确认。",
            "result_type": "answer",
            "approval_chunks": [approval_chunk],
            "question_count": len(questions),
        }
    if not items:
        return {
            "output": no_changes_output,
            "result_type": "answer",
        }
    return {"output": invalid_output, "result_type": "error"}


def _is_leader_output(chunk: Any) -> bool:
    """Return whether a team OutputSchema chunk should be shown to claw users."""
    chunk_type = getattr(chunk, "type", None)
    payload = getattr(chunk, "payload", None)
    # team.runtime_ready and team.completed are leader-level control events
    # that carry no per-member content but must be forwarded to the frontend.
    if chunk_type == "message" and isinstance(payload, dict):
        event_type_str = payload.get("event_type")
        if event_type_str in ("team.runtime_ready", "team.completed"):
            return True
    if chunk_type == "team.runtime_ready":
        return True

    role = getattr(chunk, "role", None)
    if role is None:
        return True
    if role == TeamRole.LEADER:
        return True

    role_value = getattr(role, "value", role)
    return str(role_value).strip().lower() == TeamRole.LEADER.value


def _is_teammate_output(chunk: Any) -> bool:
    """Return whether a team OutputSchema chunk is from a non-leader member."""
    role = getattr(chunk, "role", None)
    if role is None:
        return False
    if role == TeamRole.LEADER:
        return False
    role_value = getattr(role, "value", role)
    return str(role_value).strip().lower() != TeamRole.LEADER.value


def _resolve_chunk_member_name(parsed: dict[str, Any], chunk: Any) -> str:
    """Resolve the roster member name carried by a team stream chunk."""
    for candidate in (
        getattr(chunk, "source_member", None),
        getattr(chunk, "member_name", None),
        parsed.get("member_name"),
        parsed.get("from_member"),
    ):
        member_name = str(candidate or "").strip()
        if member_name:
            return member_name
    payload = getattr(chunk, "payload", None)
    if isinstance(payload, dict):
        for key in ("member_name", "from_member", "source_member"):
            member_name = str(payload.get(key) or "").strip()
            if member_name:
                return member_name
    return ""


def _enrich_teammate_event(parsed: dict[str, Any], chunk: Any) -> dict[str, Any]:
    """Enrich a parsed teammate event for relay member-card routing."""
    parsed["role"] = TeamRole.TEAMMATE.value
    member_name = _resolve_chunk_member_name(parsed, chunk)
    if member_name:
        parsed["member_name"] = member_name
    return parsed


def _enrich_leader_event(parsed: dict[str, Any], chunk: Any) -> dict[str, Any]:
    """Enrich a parsed leader event with the same attribution contract."""
    parsed["role"] = TeamRole.LEADER.value
    member_name = _resolve_chunk_member_name(parsed, chunk)
    if member_name:
        parsed["member_name"] = member_name
    return parsed


_TEAM_TOOL_RESULT_TEXT_LIMIT = 512


def _clip_tool_result_value(value: Any) -> tuple[Any, int, bool]:
    """Clip long strings inside a tool-result field.

    Returns the clipped value, the total length of strings visited, and whether
    any string was clipped. Dict and list values are walked so a nested
    ``raw_output`` string cannot bypass the limit. Containers are copied only
    when a child changes.
    """
    if isinstance(value, str):
        if len(value) <= _TEAM_TOOL_RESULT_TEXT_LIMIT:
            return value, len(value), False
        return value[:_TEAM_TOOL_RESULT_TEXT_LIMIT], len(value), True
    if isinstance(value, dict):
        original_size = 0
        truncated = False
        rebuilt: dict[Any, Any] | None = None
        for key, item in value.items():
            new_item, item_size, item_truncated = _clip_tool_result_value(item)
            original_size += item_size
            truncated = truncated or item_truncated
            if new_item is not item:
                if rebuilt is None:
                    rebuilt = dict(value)
                rebuilt[key] = new_item
        return (value if rebuilt is None else rebuilt), original_size, truncated
    if isinstance(value, (list, tuple)):
        original_size = 0
        truncated = False
        rebuilt_items: list[Any] | None = None
        for index, item in enumerate(value):
            new_item, item_size, item_truncated = _clip_tool_result_value(item)
            original_size += item_size
            truncated = truncated or item_truncated
            if new_item is not item:
                if rebuilt_items is None:
                    rebuilt_items = list(value)
                rebuilt_items[index] = new_item
        if rebuilt_items is None:
            return value, original_size, truncated
        if isinstance(value, tuple):
            return tuple(rebuilt_items), original_size, truncated
        return rebuilt_items, original_size, truncated
    return value, 0, False


def _truncate_team_tool_result_event(parsed: dict[str, Any]) -> dict[str, Any]:
    """Trim large team tool result fields before forwarding them to clients."""
    if parsed.get("event_type") != "chat.tool_result":
        return parsed

    next_event = dict(parsed)
    truncated = False
    original_size = 0
    for key in ("result", "raw_output"):
        if key not in next_event:
            continue
        new_value, value_size, value_truncated = _clip_tool_result_value(next_event[key])
        original_size += value_size
        truncated = truncated or value_truncated
        next_event[key] = new_value

    if truncated:
        next_event["truncated"] = True
        next_event["original_size"] = original_size
    return next_event


_TEAM_MEMBER_SETTLED_STATUSES = frozenset({"ready", "paused", "stopped", "shut_down"})
_TEAM_TASK_TERMINAL_STATUSES = frozenset({"completed", "cancelled"})
_TEAM_MEMBER_UNSTARTED_STATUS = "unstarted"


_POOL_RELEASE_TIMEOUT_S = 90.0
_POOL_RELEASE_POLL_S = 0.2


def _pool_entry_running(info: Any, team_name: str, session_id: str) -> bool:
    """True when this session's team is still RUNNING in the runner pool."""
    if getattr(info, "team_name", None) != team_name:
        return False
    if getattr(info, "current_session_id", None) != session_id:
        return False
    state = getattr(info, "state", None)
    return getattr(state, "value", state) == "running"


async def _await_runner_pool_release(team_name: str, session_id: str) -> None:
    """Wait out an in-flight team.session.reset before opening a new stream.

    Reset clears the local stream marker immediately, then spends a long time
    in stop_coordination. A chat.send in that window used to activate against
    the still-pooled team, get reject_running, and end with no output.
    A paused entry is left alone so the next stream can resume it.
    """
    deadline = time.monotonic() + _POOL_RELEASE_TIMEOUT_S
    wait_t0: float | None = None
    while True:
        try:
            infos = await Runner.list_active_teams()
        except Exception as exc:
            logger.warning(
                "[TeamHelpers] list active teams failed before stream: session_id=%s error=%s",
                session_id,
                exc,
            )
            return
        if not any(_pool_entry_running(info, team_name, session_id) for info in infos):
            # Pure poll wait only — do not fold force-stop into this label.
            if wait_t0 is not None:
                logger.info(
                    "[TeamHelpers] lifecycle_timing start await_pool_release "
                    "outcome=released duration_ms=%.0f",
                    (time.perf_counter() - wait_t0) * 1000,
                )
            return
        if wait_t0 is None:
            wait_t0 = time.perf_counter()
        if time.monotonic() >= deadline:
            logger.warning(
                "[TeamHelpers] runner pool still running before first stream; stopping: "
                "session_id=%s team_name=%s",
                session_id,
                team_name,
            )
            # Emit wait duration before force-stop so the two costs stay comparable
            # to the released path (same label = poll wait only).
            logger.info(
                "[TeamHelpers] lifecycle_timing start await_pool_release "
                "outcome=timeout duration_ms=%.0f",
                (time.perf_counter() - wait_t0) * 1000,
            )
            stop_t0 = time.perf_counter()
            try:
                await Runner.stop_agent_team(team_name=team_name, session_id=session_id)
            except Exception as exc:
                logger.warning(
                    "[TeamHelpers] stop stuck runner pool failed: session_id=%s error=%s",
                    session_id,
                    exc,
                )
            logger.info(
                "[TeamHelpers] lifecycle_timing start await_pool_force_stop duration_ms=%.0f",
                (time.perf_counter() - stop_t0) * 1000,
            )
            return
        await asyncio.sleep(_POOL_RELEASE_POLL_S)


def _run_agent_team_streaming(**kwargs: Any) -> AsyncIterator[Any]:
    # The public Runner facade re-yields the core generator and does not
    # propagate aclose(). Keep the core handle so early round termination runs
    # TeamRuntimeManager.finalize before broadcasting team.completed.
    return _get_global_team_runner().run_agent_team_streaming(**kwargs)


async def _team_has_unread_messages(session_id: str, handler: Any) -> bool:
    """Return whether the team database has unread direct or broadcast messages."""
    monitor = getattr(handler, "_monitor", None)
    team_agent = getattr(monitor, "_team_agent", None)
    backend = getattr(team_agent, "team_backend", None) if team_agent is not None else None
    if backend is None:
        return False
    message_manager = getattr(backend, "message_manager", None)
    if message_manager is None:
        return False

    token = set_session_id(session_id)
    try:
        return bool(await message_manager.has_unread_messages(include_broadcast=True))
    finally:
        reset_session_id(token)


async def _team_has_pending_relay_turn(session_id: str, handler: Any) -> bool:
    """True when a member still owes a relay turn (@-mentioned/invited, no output).

    Consults the leader's agent-core ``TeamBackend.has_pending_relay_turn`` —
    the single source of truth shared with the POLL_TASK completion path via
    ``is_team_completed``. The backend delivers the bounded wake nudge itself,
    so a ``True`` here also unblocks the round without any jiuwenswarm-side
    mailbox writes.
    """
    monitor = getattr(handler, "_monitor", None)
    team_agent = getattr(monitor, "_team_agent", None)
    backend = getattr(team_agent, "team_backend", None) if team_agent is not None else None
    if backend is None:
        return False
    probe = getattr(backend, "has_pending_relay_turn", None)
    if not callable(probe):
        return False

    token = set_session_id(session_id)
    try:
        return bool(await probe())
    except Exception:
        logger.debug(
            "[TeamHelpers] pending relay check failed: session_id=%s",
            session_id,
            exc_info=True,
        )
        return False
    finally:
        reset_session_id(token)


def _taskless_completion_enabled(session_id: str) -> bool:
    """Read TeamSpec.enable_taskless_completion for the session's team.

    Defaults True (the fixed taskless-completion behavior). False = an empty
    task board never settles, which is the emergency rollback for the EDGE
    path (``_team_round_settled``). Mirrors the POLL_TASK gate in agent-core
    (``team_completion`` reads ``self._blueprint.team_spec``) so the toggle
    rolls back BOTH trigger paths consistently when set False. Any accessor
    miss returns True so the toggle is purely opt-in and never breaks the
    fixed behavior on a missing/NotReady TeamAgent.
    """
    try:
        tm = get_team_manager(None)
        handler = tm.get_monitor_handler(session_id)
        if handler is None:
            return True
        # handler._monitor._team_agent is the agent-core TeamAgent, which
        # exposes ``team_spec`` (a @property -> Optional[TeamSpec]). The
        # field is ``TeamSpec.enable_taskless_completion: bool = True``.
        team_agent = getattr(getattr(handler, "_monitor", None), "_team_agent", None)
        spec = getattr(team_agent, "team_spec", None)
        return bool(getattr(spec, "enable_taskless_completion", True))
    except Exception:
        return True


async def _team_round_settled(channel_id: str | None, session_id: str) -> bool:
    """Return whether the DB-backed team state is safe to finish this round."""
    try:
        team_manager = get_team_manager(channel_id)
        handler = team_manager.get_monitor_handler(session_id)
        if handler is None:
            return False

        snapshot = await handler.get_team_snapshot()
        if not isinstance(snapshot, dict):
            return False

        for member in snapshot.get("members") or []:
            status = (
                str(member.get("status") or "").strip().lower()
                if isinstance(member, dict)
                else ""
            )
            if status in _TEAM_MEMBER_SETTLED_STATUSES:
                continue
            if status == _TEAM_MEMBER_UNSTARTED_STATUS:
                continue
            return False

        for task in snapshot.get("tasks") or []:
            status = (
                str(task.get("status") or "").strip().lower()
                if isinstance(task, dict)
                else ""
            )
            if status not in _TEAM_TASK_TERMINAL_STATUSES:
                return False

        # Empty task board: when the toggle is disabled (rollback mode), the
        # team must NOT settle via the edge path — faithful to the pre-fix
        # hang. Defaults True (via _taskless_completion_enabled) so the fixed
        # behavior is preserved on any accessor miss. Non-empty boards are
        # unaffected (their terminal check above already gates completion).
        if not (snapshot.get("tasks") or []) and not _taskless_completion_enabled(session_id):
            return False

        if await _team_has_unread_messages(session_id, handler):
            return False

        # Relay-turn guard: a member @-mentioned/invited in the
        # mailbox that never spoke afterwards still owes a turn. Blocks the
        # edge settle and lets the backend's bounded wake nudge restart the
        # relay — mirrors the POLL_TASK gate inside is_team_completed.
        if await _team_has_pending_relay_turn(session_id, handler):
            return False

        get_workflow_handler = getattr(team_manager, "get_workflow_handler", None)
        workflow_handler = (
            get_workflow_handler(session_id) if callable(get_workflow_handler) else None
        )
        if workflow_handler is not None:
            get_run_states = getattr(workflow_handler, "get_run_states", None)
            runs = get_run_states() if callable(get_run_states) else {}
            if any(not run.is_terminal for run in runs.values()):
                return False

        return True
    except Exception:
        logger.debug(
            "[TeamHelpers] team settled check failed: session_id=%s",
            session_id,
            exc_info=True,
        )
        return False


async def _finish_round_if_settled(
    channel_id: str | None,
    session_id: str,
    round_id: Any,
    *,
    reason: str,
    stream_task: asyncio.Task | None = None,
    delta_coalescer: _TeamDeltaCoalescer | None = None,
) -> bool:
    """Re-evaluate _team_round_settled; on True, broadcast processing_status
    (is_complete=True) with per-round idempotent dedup and return True so the
    caller can break the stream loop. On False, return False (no broadcast).

    The dedup (claim_round_complete) is shared with the team.completed poll
    path so exactly one is_complete frame is emitted per round even when both
    paths fire. claim_round_complete is sync (flag set before any await).
    Pending deltas are flushed before is_complete, because clients stop
    reading once that frame arrives."""
    if not await _team_round_settled(channel_id, session_id):
        return False
    tm = get_team_manager(channel_id)
    if stream_task is not None and not tm.owns_stream_task(session_id, stream_task):
        return False
    if not tm.claim_round_complete(session_id):
        return True  # already broadcast this round; idempotent
    if delta_coalescer is not None:
        await delta_coalescer.flush_all(channel_id, session_id)
    _broadcast_event(
        channel_id,
        session_id,
        {
            "event_type": "chat.processing_status",
            "session_id": session_id,
            "rid": round_id,
            "is_processing": False,
            "is_complete": True,
        },
    )
    logger.info(
        "[TeamHelpers] settle-close round: channel_id=%s session_id=%s reason=%s",
        _resolve_channel_id(channel_id),
        session_id,
        reason,
    )
    return True


def _is_duplicate_ask_user_question(
    parsed: dict[str, Any],
    emitted_request_ids: set[str],
) -> bool:
    if parsed.get("event_type") != "chat.ask_user_question":
        return False
    request_id = str(parsed.get("request_id") or "").strip()
    if not request_id:
        return False
    if request_id in emitted_request_ids:
        return True
    emitted_request_ids.add(request_id)
    return False


# Chunk types that mean "the round made progress" — any of them cancels the
# ask_user card resend watchdog. llm_usage is excluded:
# usage frames accompany the interaction chunk itself, not a continuation.
_TEAM_PROGRESS_CHUNK_TYPES = frozenset({
    "llm_output", "llm_reasoning", "content_chunk", "tool_call",
    "tool_update", "controller_output", "answer", "__interaction__",
    "message", "team.runtime_ready", "team.completed",
})

_ASK_USER_RESEND_INTERVAL_S = max(
    5.0,
    float(os.environ.get("JIUWENSWARM_TEAM_ASK_USER_RESEND_INTERVAL_S", "60") or 60),
)
_ASK_USER_RESEND_MAX = max(
    1, int(os.environ.get("JIUWENSWARM_TEAM_ASK_USER_RESEND_MAX", "5") or 5)
)


async def _resend_sleep(seconds: float) -> None:
    """Indirection over ``asyncio.sleep`` so tests can gate watchdog ticks.

    The resend interval is wall-clock paced; tests that must not depend on
    event-loop scheduling latency (loaded CI workers) monkeypatch this hook
    with a deterministically released gate instead.
    """
    await asyncio.sleep(seconds)


async def _resend_ask_user_loop(
    channel_id: str | None,
    session_id: str,
    event: dict[str, Any],
) -> None:
    """Re-broadcast a chat.ask_user_question card while the round stays quiet.

    Defense-in-depth for interaction-frame delivery loss:
    if the frontend misses the card it can never answer and the server waits
    forever. Resend the same request_id periodically; any real progress chunk
    cancels the loop.
    """
    request_id = str(event.get("request_id") or "")
    for attempt in range(1, _ASK_USER_RESEND_MAX + 1):
        await _resend_sleep(_ASK_USER_RESEND_INTERVAL_S)
        logger.warning(
            "[TeamHelpers] ask_user card not answered; resending:"
            " channel_id=%s session_id=%s request_id=%s attempt=%s/%s",
            _resolve_channel_id(channel_id),
            session_id,
            request_id,
            attempt,
            _ASK_USER_RESEND_MAX,
        )
        _broadcast_event(channel_id, session_id, dict(event))
    logger.error(
        "[TeamHelpers] ask_user card still unanswered after %s resends:"
        " channel_id=%s session_id=%s request_id=%s",
        _ASK_USER_RESEND_MAX,
        _resolve_channel_id(channel_id),
        session_id,
        request_id,
    )


def _arm_ask_user_resend(
    pending: dict[str, asyncio.Task],
    channel_id: str | None,
    session_id: str,
    event: dict[str, Any],
) -> None:
    request_id = str(event.get("request_id") or "")
    if not request_id:
        return
    existing = pending.pop(request_id, None)
    if existing is not None and not existing.done():
        existing.cancel()
    pending[request_id] = asyncio.create_task(
        _resend_ask_user_loop(channel_id, session_id, event)
    )


def _cancel_ask_user_resends(pending: dict[str, asyncio.Task]) -> None:
    for task in pending.values():
        if not task.done():
            task.cancel()
    pending.clear()


def _team_processing_done_chunk(
    request_id: str,
    channel_id: str | None,
    session_id: str,
) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload={
            "event_type": "chat.processing_status",
            "session_id": session_id,
            "is_processing": False,
            "is_complete": True,
        },
        is_complete=False,
    )


def _group_team_evolution_approvals(
    session_id: str,
    events: list[Any],
) -> tuple[dict[str, list[Any]], list[str]]:
    def _warn_missing_request_id(warn_session_id: str) -> None:
        logger.warning(
            "[TeamHelpers] team evolution approval missing request_id: session_id=%s",
            warn_session_id,
        )

    return group_evolution_approvals(
        session_id,
        events,
        warn_missing_request_id=_warn_missing_request_id,
    )


def ensure_team_evolution_watcher(
    channel_id: str | None,
    session_id: str,
    *,
    source: str = "unknown",
) -> None:
    """Launch the per-session team evolution monitor once the team session is ready."""
    tm = get_team_manager(channel_id)
    watcher = tm.get_team_evolution_watcher(session_id)
    if watcher is not None and not watcher.done():
        logger.info(
            "[TeamHelpers] evolution monitor already running: channel_id=%s session_id=%s source=%s",
            channel_id,
            session_id,
            source,
        )
        return

    rail = tm.get_team_skill_rail(session_id)
    if rail is None:
        mark_deferred = getattr(tm, "mark_team_evolution_watcher_deferred", None)
        if callable(mark_deferred):
            mark_deferred(session_id)
        logger.warning(
            "[TeamHelpers] no TeamSkillEvolutionRail found, evolution watcher launch deferred: session_id=%s source=%s",
            session_id,
            source,
        )
        return

    logger.info(
        "[TeamHelpers] launching evolution monitor: channel_id=%s session_id=%s source=%s",
        channel_id,
        session_id,
        source,
    )
    task = asyncio.create_task(
        _watch_team_evolution_and_push(channel_id, session_id, rail)
    )
    setattr(task, "_team_channel_id", channel_id)
    setattr(task, "_team_session_id", session_id)
    task.add_done_callback(_on_team_watcher_done)
    tm.register_team_evolution_watcher(session_id, task)



async def _handle_team_slash_command(
    channel_id: str | None,
    session_id: str,
    query: str,
    *,
    defer_missing_rail: bool = False,
    skills_dir: str | list[str] | None = None,
    language: str = "cn",
) -> dict[str, Any] | None:
    """Handle team-only slash commands before entering the team stream."""
    stripped = str(query or "").strip()
    if not (
        stripped.startswith("/evolve_list")
        or stripped.startswith("/evolve_rebuild")
        or stripped.startswith("/evolve_rollback")
        or stripped.startswith("/evolve_simplify")
        or stripped == "/evolve"
        or stripped.startswith("/evolve ")
    ):
        return None

    if stripped == "/evolve":
        return {
            "output": "请补充 Skill 名称：`/evolve <skill_name> [user_query]`",
            "result_type": "error",
        }

    resolved_skills_dir = skills_dir or _resolve_team_slash_skills_dir(session_id)
    if resolved_skills_dir is None:
        if defer_missing_rail:
            return None
        return {
            "output": "团队技能演进不可用：未找到团队 Skill 目录。",
            "result_type": "error",
        }

    return await handle_evolution_slash_command(
        stripped,
            EvolutionSlashContext(
                mode="team",
                session_id=session_id,
                skills_dir=resolved_skills_dir,
                evolution_enabled=True,
                language=language,
        ),
    )


async def _execute_team_slash_rebuild(
    slash_result: dict[str, Any],
    *,
    skills_dir: str | list[str] | None,
    rebuild_skill: Any | None,
) -> dict[str, Any]:
    """Run shared rebuild pipeline for team `/evolve_rebuild`."""
    skill_name = str(slash_result.get("skill_name") or "").strip()
    user_intent = slash_result.get("user_intent")
    if user_intent is not None:
        user_intent = str(user_intent).strip() or None
    if not callable(rebuild_skill):
        return {
            "result_type": "error",
            "output": "团队模式下重建不可用：未绑定 rebuild 实现。",
        }
    params: dict[str, Any] = {"name": skill_name}
    if user_intent is not None:
        params["user_intent"] = user_intent
    if skills_dir is not None:
        if isinstance(skills_dir, (list, tuple)):
            dirs = [str(item).strip() for item in skills_dir if str(item).strip()]
        else:
            dirs = [str(skills_dir).strip()] if str(skills_dir).strip() else []
        if dirs:
            params["skills_dirs"] = dirs
    try:
        merge = await rebuild_skill(params)
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] /evolve_rebuild failed: skill=%s error=%s",
            skill_name,
            exc,
        )
        return {
            "result_type": "error",
            "output": str(exc) or f"Skill '{skill_name}' 重建失败。",
        }
    if not isinstance(merge, dict) or not merge.get("success"):
        return {
            "result_type": "error",
            "output": f"Skill '{skill_name}' 重建失败。",
        }
    new_version = merge.get("new_version")
    version_text = f"`{new_version}`" if new_version else "新版本"
    return {
        "result_type": "answer",
        "output": (
            f"Skill '{skill_name}' 已采纳演进经验并生成版本 {version_text}。"
        ),
        "new_version": new_version,
        "name": skill_name,
        "cleared": merge.get("cleared"),
    }


def _resolve_team_slash_skills_dir(session_id: str) -> str | None:
    """Return the Skill library for team slash commands, if the session is a team."""
    metadata = get_session_metadata(session_id)
    team_name = str(metadata.get("team_name") or "").strip()
    if not team_name:
        return None
    from jiuwenswarm.common.utils import primary_team_skill_library_dir

    return str(primary_team_skill_library_dir())


def _team_spec_skills_dir(team_spec: Any) -> str:
    """Return the primary Skill library used by team slash/evolution paths.

    Aligns with member rail assembly (:func:`primary_team_skill_library_dir`)
    so Ace SHARED deployments evolve the same library members can see.
    ``team_spec`` is accepted for call-site compatibility; teams no longer own
    a mirrored ``skills/`` directory.
    """
    del team_spec
    from jiuwenswarm.common.utils import primary_team_skill_library_dir

    return str(primary_team_skill_library_dir())


def _team_spec_monitor_roots(team_spec: Any, session_id: str | None = None) -> list[str]:
    """Return team/member workspace roots where file-op history may be written."""
    roots: list[str] = []

    def add_root(value: Any) -> None:
        raw = str(value or "").strip()
        if not raw:
            return
        try:
            root = str(Path(raw).expanduser().resolve())
        except Exception:
            root = raw
        if root not in roots:
            roots.append(root)

    workspace = getattr(team_spec, "workspace", None)
    root_path = str(getattr(workspace, "root_path", "") or "").strip()
    team_name = str(getattr(team_spec, "team_name", "") or "").strip()
    home = team_home(team_name)
    add_root(root_path or str(home / "team-workspace"))
    add_root(home / "workspaces")
    if session_id and team_name:
        # 与读取侧 get_session_extra_history_roots / team_session_worktrees_dir 对齐:
        # 对 session_id 做 sanitize,避免含特殊字符时持久化"幽灵路径"
        # (raw sid 未经 sanitize,与实际 worktree 目录不一致)。
        # 此处用已 import 的 team_home(可被测试 patch)而非 team_session_worktrees_dir
        # (后者内部调用 openjiuwen 自身的 team_home,无法被 monkeypatch)。
        add_root(home / "sessions" / _safe_team_path_segment(session_id) / "worktrees")

    agents = getattr(team_spec, "agents", None)
    if isinstance(agents, dict):
        for member_name, member_spec in agents.items():
            member_workspace = getattr(member_spec, "workspace", None)
            add_root(getattr(member_workspace, "root_path", None))
            add_root(home / "workspaces" / f"{member_name}_workspace")
            # 兜底: member 可能使用 independent_member_workspace(位于 team_home 之外,
            # get_openjiuwen_home()/{member}_workspace),仅靠上面的 home/workspaces
            # 无法覆盖,需显式补上,否则该 member 的 file_ops 不会被收集。
            try:
                add_root(str(independent_member_workspace(str(member_name))))
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "[TeamHelpers] failed to resolve independent member workspace: "
                    "member=%s error=%s",
                    member_name,
                    exc,
                )

    return roots


def _persist_team_file_monitor_roots(session_id: str, team_spec: Any) -> None:
    roots = _team_spec_monitor_roots(team_spec, session_id=session_id)
    if not roots:
        return
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            _enqueue_write,
            _read_metadata,
        )

        metadata = _read_metadata(session_id, cache_bust=True)
        if not metadata:
            for _ in range(3):
                time.sleep(0.05)
                metadata = _read_metadata(session_id, cache_bust=True)
                if metadata:
                    break
            if not metadata:
                # metadata.json 尚未初始化: 此时无法持久化 team_file_monitor_roots。
                # 读取侧 get_session_extra_history_roots 会基于 team_name 兜底推断标准
                # 布局路径,功能不丢失,但记录 warning 便于排查 metadata 初始化时序问题。
                logger.warning(
                    "[TeamHelpers] cannot persist team_file_monitor_roots: "
                    "metadata not initialized, session=%s",
                    session_id,
                )
                return
        existing = metadata.get("team_file_monitor_roots")
        # 直接替换而非合并: team_spec 是当前 team 组成的权威来源,
        # 合并旧 root 会导致已移除成员的 workspace 路径累积无法清理。
        if roots == existing:
            return
        metadata["team_file_monitor_roots"] = roots
        _enqueue_write(
            session_id,
            metadata,
            preserve_pin_fields=True,
            sync_write=True,
        )
    except Exception as exc:  # noqa: BLE001
        # 写盘失败会影响 last_turn 文件追踪(读取侧只能靠 team_name 兜底推断,
        # 无法覆盖 independent_member_workspace 等非标准布局),升级为 warning
        # 以便在日志中及时发现。
        logger.warning(
            "[TeamHelpers] failed to persist team file monitor roots: session=%s error=%s",
            session_id,
            exc,
        )


async def _start_team_stream_round(
    *,
    channel_id: str | None,
    session_id: str,
    request_id: str,
    team_manager: Any,
    team_name: str,
    team_spec: Any,
    query: str,
    hide_dm: bool = False,
    debug: bool = False,
    source: str = "first",
    sessions_root: str | Path | None = None,
    explicit_skills: Sequence[str] | None = None,
) -> asyncio.Queue:
    """Start a team stream round and register its waiter queue."""
    # Sync team observability with current config before streaming.
    # Runner.run_agent_team_streaming auto-attaches handlers when
    # is_initialized() is True; this call ensures init/shutdown
    # matches the latest config toggle.
    from jiuwenswarm.agents.harness.team.team_manager import sync_team_observability

    sync_team_observability()
    await team_manager.prepare_runtime_activation(session_id, team_name)
    request_queue: asyncio.Queue = asyncio.Queue()
    team_manager.add_waiter(session_id, request_id, request_queue)
    logger.info(
        "[TeamHelpers] %s team request: channel_id=%s session_id=%s",
        source,
        _resolve_channel_id(channel_id),
        session_id,
    )

    stream_envs: dict[str, Any] = {}
    if hide_dm:
        stream_envs["hide_dm"] = True
    if debug:
        stream_envs[_STREAM_TRACE_ENV_KEY] = "1"
    round_id = increment_session_round_count(session_id)
    consume_kwargs: dict[str, Any] = {
        "round_id": round_id,
        "envs": stream_envs or None,
        "sessions_root": sessions_root,
    }
    # Keep the native call shape for ordinary requests: only a non-empty
    # explicit selection adds the keyword, so the default chain is unchanged.
    normalized_explicit_skills = normalize_explicit_skills(explicit_skills)
    if normalized_explicit_skills:
        consume_kwargs["explicit_skills"] = list(normalized_explicit_skills)
    stream_task = asyncio.create_task(
        _consume_stream_with_query(
            channel_id,
            session_id,
            team_spec,
            query,
            **consume_kwargs,
        )
    )
    team_manager.register_stream_task(session_id, stream_task)
    return request_queue


def _bind_round_image_files_to_agent(
    team_agent: Any, image_files: list[dict[str, Any]]
) -> bool:
    """把本轮上传清单写进 live leader harness 的 build context。

    team 运行期跨轮复用：成员 agent 的 spec / build context 在首次创建时就固定，
    后续轮次的 ``get_swarm_enriched_team_spec`` 返回值不会被 pool 里的 runtime 使用。
    因此非首轮上传必须写进 **live** harness 的 ``request_metadata``——openjiuwen 每轮
    从同一 build context 重建 NativeHarness，provider 在 rail 构造时读到的就是新清单。
    """
    try:
        harness = getattr(team_agent, "harness", None)
        build_context = getattr(harness, "build_context", None)
        request_metadata = getattr(build_context, "request_metadata", None)
        if not isinstance(request_metadata, dict):
            return False
        from jiuwenswarm.agents.harness.common.multimodal import (
            store_team_request_image_files,
        )

        store_team_request_image_files(request_metadata, image_files)
        return True
    except Exception:
        logger.debug(
            "[TeamHelpers] bind round image files failed: %r", team_agent, exc_info=True
        )
        return False


def _normalize_round_image_files(image_files: Any) -> list[dict[str, Any]]:
    """Normalize the adapter-provided upload manifest for the build-context channel."""
    if not isinstance(image_files, list):
        return []
    return [dict(item) for item in image_files if isinstance(item, dict)]


async def _bind_round_image_files(
    team_name: str, image_files: list[dict[str, Any]]
) -> None:
    """Refresh the live team runtime's upload manifest for the coming round."""
    if not team_name:
        return
    try:
        team_agent = await _current_pool_team_agent(team_name)
    except Exception:
        team_agent = None
    if team_agent is not None:
        _bind_round_image_files_to_agent(team_agent, image_files)
    # 非 pool 场景（create/cold recover）由 fresh spec 的 build_context 承载，
    # request_metadata 已在 enrich 前写好；这里无需再处理。


async def process_team_message_stream(
    request: Any,
    inputs: dict[str, Any],
    deep_agent: DeepAgent,
    *,
    image_files: list[dict[str, Any]] | None = None,
    config_base: dict[str, Any] | None = None,
    sessions_root: str | Path | None = None,
    rebuild_skill: Any | None = None,
    explicit_skills: Sequence[str] | None = None,
) -> AsyncIterator[AgentResponseChunk]:
    """Process a team-mode streaming request.

    ``rebuild_skill`` is an optional async callable matching
    ``generate_evolution_merge_version(params)`` for ``/evolve_rebuild``.

    Server callers can supply ``explicit_skills`` for this round. Otherwise
    only the slash-equivalent delivery selection is read from metadata
    (see :func:`resolve_explicit_skills`). An empty selection leaves the
    native team input untouched.
    """
    session_id = request.session_id or "default"
    rid = request.request_id
    channel_id = request.channel_id

    team_manager = get_team_manager(channel_id)
    language = _resolve_request_language(request)
    query = _normalize_team_query(
        inputs.get("query", ""),
        channel_id=channel_id,
        language=language,
    )
    query_text = query if isinstance(query, str) else ""
    # Trusted explicit Skill selection for this round. Empty for ordinary
    # requests, which keeps the native team input untouched.
    explicit_skills = normalize_explicit_skills(
        explicit_skills
    ) or resolve_explicit_skills(request, inputs)
    try:
        from jiuwenswarm.agents.harness.team.remote_member_bootstrap import (
            wait_for_pending_shutdown_cleanup_for_session,
        )

        await wait_for_pending_shutdown_cleanup_for_session(session_id)
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] waiting for pending shutdown cleanup failed: session_id=%s error=%s",
            session_id,
            exc,
        )
    # is_first_request 判断：
    # 1. stream task 存在 → False
    # 2. 已有同 session 的 waiter → False
    # 3. session 已初始化过 team runtime → False
    # 4. 否则 → True（首次请求，需要创建 team spec + stream）
    params = request.params if isinstance(getattr(request, "params", None), dict) else {}

    is_control_continuation = is_team_control_continuation(request, query)
    has_active_waiters = team_manager.has_waiters(session_id)
    reuse_active_waiter = is_control_continuation and has_active_waiters
    is_first_request = (
        not team_manager.has_stream_task(session_id)
        and not has_active_waiters
        and not team_manager.is_session_initialized(session_id)
    )
    request_queue: asyncio.Queue | None = None

    hide_dm = False
    debug = False
    if is_first_request:
        preparation = await _prepare_first_team_request(
            team_manager=team_manager,
            session_id=session_id,
            channel_id=channel_id,
            request_id=rid,
            query=query,
        )
        if preparation.error_chunks is not None:
            _note_team_permission_resume_landing(query, False)
            for chunk in preparation.error_chunks:
                yield chunk
            return
        if preparation.recovered_runtime:
            is_first_request = False
        else:
            query = preparation.query
            query_text = query if isinstance(query, str) else ""
            hide_dm = preparation.hide_dm
            debug = preparation.debug

    try:
        request_metadata = dict(request.metadata or {})
        from jiuwenswarm.common.request_identity import apply_routing_metadata
        from jiuwenswarm.gateway.cron.enterprise_gate import extract_routing_triple

        group_id, bot_id, user_id = extract_routing_triple(request.metadata, getattr(request, "params", None))
        routing = {}
        if group_id:
            routing["group_id"] = group_id
        if bot_id:
            routing["bot_id"] = bot_id
        if user_id:
            routing["user_id"] = user_id
        request_metadata = apply_routing_metadata(request_metadata, routing)
        # V2: 若请求携带 member_name（由 Gateway resolve_member_by_user 反查注入），
        # 在前拼接 $sender，让 OpenJiuwen 识别发言人身份。
        # 规则：
        #   - 消息中有 @mention → $member_name @target body（保留显式 @）
        #   - 消息中无 @ → $member_name body（不自动拼接 @team_leader，
        #     HumanAgent 可直接与自己扮演的 agent 对话，如 $reviewer-1 看一下当前有哪些任务）
        member_name = str(request_metadata.get("member_name") or "").strip()
        if member_name and query_text and not query_text.startswith("$"):
            query = f"${member_name} {query_text}"
            query_text = query if isinstance(query, str) else str(query)
            logger.info(
                "[TeamHelpers] prefixed query with member identity: member=%s session=%s query_preview=%s",
                member_name,
                session_id,
                _safe_query_preview(query),
            )
        # 卡片窗口选用只信本请求 params（对齐 Deep）；params 未带/非 dict 时显式
        # 清掉信封 metadata 注入，与下方图片清单「外部 metadata 同键不可信」同边界。
        from jiuwenswarm.server.runtime.agent_adapter.deep.context_window import (
            SELECTED_CONTEXT_WINDOW_KEY,
        )

        params_for_window = getattr(request, "params", None)
        if (
            isinstance(params_for_window, dict)
            and SELECTED_CONTEXT_WINDOW_KEY in params_for_window
        ):
            request_metadata[SELECTED_CONTEXT_WINDOW_KEY] = params_for_window.get(
                SELECTED_CONTEXT_WINDOW_KEY
            )
        else:
            request_metadata.pop(SELECTED_CONTEXT_WINDOW_KEY, None)

        if isinstance(getattr(request, "params", None), dict):
            request_metadata.setdefault("mode", request.params.get("mode"))
            request_metadata.setdefault(
                "supports_user_interaction",
                request.params.get("supports_user_interaction") is not False,
            )
            # auto 档开关：成员 rail 拿不到 run_context，改从自身
            # BuildContext.request_metadata 读；这里让它随 build_context_seed 带到成员侧。
            request_metadata.setdefault(
                "enable_routing", request.params.get("enable_routing") is True
            )
        # 外部记忆上报键：OfficeAce 记忆 pc-threads/{thread_id}/messages 用业务
        # 对话 ID（请求顶层属性，由 relay chat.send 透传）。成员 rail 拿不到
        # adapter 的 session 绑定镜像，随 build_context_seed 带到成员侧，由
        # swarm.team_external_memory rail 消费；覆盖写——同键不信外部 metadata。
        request_metadata["thread_id"] = (
            str(getattr(request, "thread_id", "") or "").strip() or None
        )
        # 原生图片输入：team 成员拿不到 adapter 的 agent 属性镜像，上传清单要随
        # build context 到成员侧；这里**覆盖写**（同键可能来自请求 metadata，不能
        # 被外部值当成可信清单），空列表即清除上一轮残留。
        round_image_files = _normalize_round_image_files(image_files)
        from jiuwenswarm.agents.harness.common.multimodal import (
            store_team_request_image_files,
        )

        store_team_request_image_files(request_metadata, round_image_files)
        resolved_mode = str(request_metadata.get("mode") or "").strip()
        # Relay-provided model_ref is authoritative for a uniform selection or
        # a member-level auto assignment. A name-only request remains a
        # compatibility fallback for members without explicit model config.
        params_obj = getattr(request, "params", None)
        requested_model_name = (
            str(params_obj.get("model_name") or "").strip()
            if isinstance(params_obj, dict)
            else ""
        ) or None
        requested_model_ref = (
            str(params_obj.get("model_ref") or "").strip()
            if isinstance(params_obj, dict)
            else ""
        ) or None
        # Provider-based assembly: build members from the shared config source,
        # no pre-built parent DeepAgent required.
        # Session-level swarmflow overlay: request params > metadata.
        # No session override → None / partial dict so team-template fields stay.
        # worktree: project_dir selected → arm; absent → omit (keep team worktree).
        swarmflow_config = _resolve_session_swarmflow_config(
            params_obj if isinstance(params_obj, dict) else None,
            config_base if isinstance(config_base, dict) else get_config(),
            session_id=session_id,
            project_dir=request_metadata.get("project_dir"),
        )
        runtime_context: dict[str, Any] = {}
        if config_base is not None:
            runtime_context["config_base"] = config_base
        if sessions_root is not None:
            runtime_context["sessions_root"] = sessions_root
        team_spec = await team_manager.get_swarm_enriched_team_spec(
            session_id=session_id,
            mode=resolved_mode,
            project_dir=request_metadata.get("project_dir"),
            request_id=rid,
            channel_id=channel_id,
            request_metadata=request_metadata,
            requested_model_name=requested_model_name,
            requested_model_ref=requested_model_ref,
            swarmflow_config=swarmflow_config,
            **runtime_context,
        )
        if ("deliberative-delivery" in explicit_skills
                or query_text.strip().split(maxsplit=1)[:1] == ["/deliberative-delivery"]):
            from jiuwenswarm.common import config as _sandbox_cfg
            from .delivery_isolation import seal_delivery_mounts
            from .delivery_models import apply_delivery_models

            from openjiuwen.agent_teams.schema import events as core_events

            if not hasattr(core_events, "DeliveryProgressEvent"):
                raise ValueError("Protected delivery requires agent-core with delivery progress support")
            _sandbox_rt = _sandbox_cfg.get_sandbox_runtime()
            if _sandbox_rt.get("enabled") and not _sandbox_cfg.is_dll_sandbox_enabled():
                seal_delivery_mounts(team_spec, request_metadata.get("project_dir"))
            else:
                logger.info(
                    "[TeamHelpers] deliberative-delivery running without JiuwenBox sandbox "
                    "(sandbox.enabled=%s); skipping mount sealing",
                    bool(_sandbox_rt.get("enabled")),
                )
            team_spec = apply_delivery_models(
                team_spec, request_metadata.get("project_dir"), query_text, session_id,
                explicitly_selected="deliberative-delivery" in explicit_skills,
            )
        if (
            isinstance(params_obj, dict)
            and params_obj.get("enable_swarmflow") is not None
        ):
            persist_session_swarmflow_config(session_id, swarmflow_config)
        _persist_team_file_monitor_roots(session_id, team_spec)
    except Exception as exc:
        logger.exception("[TeamHelpers] TeamAgent create failed: %s", exc)
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload=build_chat_error_event(
                {"code": "team_create_failed"},
                str(exc),
            ),
            is_complete=False,
        )
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload=None,
            is_complete=True,
        )
        return

    team_name = team_spec.team_name
    team_skills_dir = _team_spec_skills_dir(team_spec)

    slash_result = await _handle_team_slash_command(
        channel_id,
        session_id,
        query_text,
        skills_dir=team_skills_dir,
    )
    if slash_result is not None:
        approval_chunks = slash_result.get("approval_chunks")
        if isinstance(approval_chunks, list) and approval_chunks:
            for chunk in approval_chunks:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=channel_id,
                    payload=chunk,
                    is_complete=False,
                )
            yield _team_processing_done_chunk(rid, channel_id, session_id)
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload={"event_type": "chat.done"},
                is_complete=True,
            )
            return

        if str(slash_result.get("action") or "").strip() == "run_rebuild_inline":
            slash_result = await _execute_team_slash_rebuild(
                slash_result,
                skills_dir=team_skills_dir,
                rebuild_skill=rebuild_skill,
            )
            slash_result = evolution_slash_result(
                evolution_slash_command_name(query_text),
                slash_result,
                warning_phrases=TEAM_EVOLUTION_SLASH_WARNING_PHRASES,
            )
            result_type = str(slash_result.get("result_type", "answer")).strip().lower()
            content = str(slash_result.get("output", ""))
            slash_meta = {
                "source": slash_result.get("source"),
                "slash_command": slash_result.get("slash_command"),
                "display_level": slash_result.get("display_level"),
            }
            payload = (
                {
                    "event_type": "chat.error",
                    "code": str(
                        slash_result.get("code")
                        or slash_result.get("error_code")
                        or "team_slash_command_failed"
                    ),
                    "error": content,
                    **slash_meta,
                }
                if result_type == "error"
                else {"event_type": "chat.final", "content": content, **slash_meta}
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=payload,
                is_complete=False,
            )
            yield _team_processing_done_chunk(rid, channel_id, session_id)
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=None,
                is_complete=True,
            )
            return

        prompt = str(slash_result.get("followup_prompt", "") or "").strip()
        if prompt:
            query = prompt
        else:
            slash_result = evolution_slash_result(
                evolution_slash_command_name(query_text),
                slash_result,
                warning_phrases=TEAM_EVOLUTION_SLASH_WARNING_PHRASES,
            )
            result_type = str(slash_result.get("result_type", "answer")).strip().lower()
            content = str(slash_result.get("output", ""))
            slash_meta = {
                "source": slash_result.get("source"),
                "slash_command": slash_result.get("slash_command"),
                "display_level": slash_result.get("display_level"),
            }
            payload = (
                {
                    "event_type": "chat.error",
                    "code": str(
                        slash_result.get("code")
                        or slash_result.get("error_code")
                        or "team_slash_command_failed"
                    ),
                    "error": content,
                    **slash_meta,
                }
                if result_type == "error"
                else {"event_type": "chat.final", "content": content, **slash_meta}
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=payload,
                is_complete=False,
            )
            yield _team_processing_done_chunk(rid, channel_id, session_id)
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=None,
                is_complete=True,
            )
            return

    # 原生图片输入清单绑定：只给"确实会开新一轮"的请求刷新 live build context。
    # - slash 命令（上方各早退 return）与权限 / ask_user 控制续写都不新开 round：
    #   控制续写（reuse_active_waiter）只把作答投递给既有 waiter，其 image_files 由
    #   adapter 传空，若在此覆盖写会把 live 清单清空——该图片轮后续新建的成员
    #   harness / 上下文溢出重建会读到空清单，`[image #n]` 被判定不在清单内丢弃，
    #   原生图片输入失效（CR-9634-6）。
    # - 首轮 / 冷恢复与普通 follow-up 新轮必须绑定，且必须在投递 query
    #   （team_manager.interact / _start_team_stream_round）之前：openjiuwen 每轮用
    #   同一 build context 重建 NativeHarness，投递后再写就赶不上本轮成员的 rail 构造。
    # - 失败早退路径（cancel 拆除在途 / gate_closed / interact 失败）仍会先写入清单，
    #   与修复前一致；这些请求不新开 round，清单不会被该轮读取，下一轮投递前必再覆盖。
    if not reuse_active_waiter:
        await _bind_round_image_files(team_name, round_image_files)

    try:
        first_request_source = "first"
        if not is_first_request:
            logger.info(
                "[TeamHelpers] follow-up team request: channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            # An unsettled cancellation cannot safely accept a follow-up or rebuild.
            settled = True
            if _team_manager_has_pending_cancel(team_manager, session_id):
                logger.info(
                    "[TeamHelpers] follow-up deferred by pending cancel teardown: "
                    "channel_id=%s session_id=%s request_id=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    rid,
                )
                wait_t0 = time.perf_counter()
                settled = await _wait_team_cancel_settled(team_manager, session_id)
                logger.info(
                    "[TeamHelpers] lifecycle_timing followup wait_cancel_settled duration_ms=%.0f",
                    (time.perf_counter() - wait_t0) * 1000,
                )
                logger.info(
                    "[TeamHelpers] follow-up resume after cancel teardown wait: "
                    "channel_id=%s session_id=%s request_id=%s settled=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    rid,
                    settled,
                )
            stopping = getattr(team_manager, "is_runtime_stopping", None)
            if settled and callable(stopping):
                settled = not await stopping(session_id)
            if not settled:
                yield AgentResponseChunk(
                    request_id=rid, channel_id=channel_id,
                    payload={"event_type": "chat.error", "code": "team_stopping",
                             "error": _INTERACT_REASON_ERROR_MAP["stopping"]},
                    is_complete=False,
                )
                yield AgentResponseChunk(request_id=rid, channel_id=channel_id,
                                         payload=None, is_complete=True)
                return

            if not reuse_active_waiter and not _is_cron_request_id(rid):
                team_manager.reset_seen_team_events(session_id)
                team_manager.reset_round_complete(session_id)
                team_manager.reset_workflow_completed(session_id)
                request_queue = asyncio.Queue()
                team_manager.add_waiter(session_id, rid, request_queue)
                logger.info(
                    "[TeamHelpers] follow-up team request registered own waiter before delivery: "
                    "channel_id=%s session_id=%s request_id=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    rid,
                )
                # Restore the task board only after cancellation checks pass.
                # Live team.task events still replace these entries by taskId.
                await _broadcast_team_state_snapshot(channel_id, session_id)

            # Control continuations reuse the waiter that was active before
            # delivery. Other follow-ups already own the current request queue.
            if query:
                if (
                    "deliberative-delivery" in explicit_skills
                    and isinstance(query, str)
                    and query.lstrip().split(maxsplit=1)[:1] != ["/deliberative-delivery"]
                ):
                    query = f"/deliberative-delivery {query}"
                success, reason = await team_manager.interact(session_id, query)
                if not success:
                    logger.warning(
                        "[TeamHelpers] interact failed: channel_id=%s session_id=%s reason=%s query=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        reason,
                        _safe_query_preview(query),
                    )
                    first_request_ready = False
                    if _is_followup_delivery_boundary_reason(reason):
                        boundary_result = await _deliver_followup_interact_across_boundary(
                            team_manager,
                            session_id,
                            query,
                            initial_reason=reason,
                        )
                        success = boundary_result.success
                        reason = boundary_result.reason
                        first_request_ready = boundary_result.first_request_ready
                    if not success and first_request_ready:
                        preparation = await _prepare_first_team_request(
                            team_manager=team_manager,
                            session_id=session_id,
                            channel_id=channel_id,
                            request_id=rid,
                            query=query,
                        )
                        if preparation.error_chunks is not None:
                            _note_team_permission_resume_landing(query, False)
                            for chunk in preparation.error_chunks:
                                yield chunk
                            return
                        is_first_request = not preparation.recovered_runtime
                        if is_first_request:
                            if request_queue is not None:
                                team_manager.remove_waiter(session_id, rid)
                                request_queue = None
                            first_request_source = "follow-up fallback"
                            query = preparation.query
                            hide_dm = preparation.hide_dm
                            debug = preparation.debug
                            logger.info(
                                "[TeamHelpers] follow-up interact reclassified by first-request condition: "
                                "channel_id=%s session_id=%s reason=%s",
                                _resolve_channel_id(channel_id),
                                session_id,
                                reason,
                            )
                    elif not success and _is_followup_delivery_boundary_reason(reason):
                        reason = reason or "gate_closed"
                    if not success and not is_first_request:
                        _note_team_permission_resume_landing(query, False)
                        final_reason = reason or ""
                        # gate_closed 是 shutdown race（leader stream 正在收尾），静默结束流
                        if final_reason == "gate_closed":
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=channel_id,
                                payload=None,
                                is_complete=True,
                            )
                            return
                        error_msg = _INTERACT_REASON_ERROR_MAP.get(
                            final_reason,
                            "Failed to send message, please try again later",
                        )
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload={
                                "event_type": "chat.error",
                                "code": "team_interact_failed",
                                "error": error_msg,
                            },
                            is_complete=False,
                        )
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload=None,
                            is_complete=True,
                        )
                        return
                _note_team_permission_resume_landing(query, bool(success))

            if not is_first_request:
                if reuse_active_waiter:
                    logger.info(
                        "[TeamHelpers] control continuation submitted to existing waiter: "
                        "channel_id=%s session_id=%s request_id=%s source=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        rid,
                        params.get("source"),
                    )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload={
                            "event_type": "chat.processing_status_deferred",
                            "session_id": session_id,
                        },
                        is_complete=False,
                    )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=None,
                        is_complete=True,
                    )
                    return

                if _is_cron_request_id(rid):
                    request_queue = asyncio.Queue()
                    team_manager.add_waiter(session_id, rid, request_queue)
                    logger.info(
                        "[TeamHelpers] cron follow-up team request waits for round: "
                        "channel_id=%s session_id=%s request_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        rid,
                    )
                    round_state = new_cron_team_round_state()
                    try:
                        async for event in _wait_for_cron_team_round_events(
                            request_queue=request_queue,
                            round_state=round_state,
                            request_id=rid,
                            channel_id=channel_id,
                            session_id=session_id,
                        ):
                            _cron_agent_ref, _cron_meta = _build_team_event_chunk_meta(event)
                            yield AgentResponseChunk(
                                request_id=rid,
                                channel_id=channel_id,
                                payload=event,
                                agent_ref=_cron_agent_ref,
                                metadata=_cron_meta,
                                is_complete=False,
                            )
                    finally:
                        team_manager.remove_waiter(session_id, rid)
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=None,
                        is_complete=True,
                    )
                    return

                logger.info(
                    "[TeamHelpers] follow-up team request waits for round with own waiter: "
                    "channel_id=%s session_id=%s request_id=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    rid,
                )
                saw_team_completed = False
                try:
                    while True:
                        try:
                            event = await asyncio.wait_for(request_queue.get(), timeout=0.1)
                        except asyncio.TimeoutError:
                            if not team_manager.has_stream_task(session_id):
                                break
                            continue
                        if not isinstance(event, dict):
                            continue
                        _agent_ref, _metadata = _build_team_event_chunk_meta(event)
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload=event,
                            agent_ref=_agent_ref,
                            metadata=_metadata,
                            is_complete=False,
                        )
                        if event.get("event_type") == "team.completed":
                            saw_team_completed = True
                            break
                finally:
                    team_manager.remove_waiter(session_id, rid)
                if not saw_team_completed:
                    # waiter 因流任务消失而退出：查终态记录区分"被 cancel/pause
                    # 拆除"与"其他退出"。被中断时先发 chat.error 如实上报
                    # （relay-claw 渲染为非成功终态），不再无条件假报完成。
                    terminal_state = team_manager.get_session_terminal_state(session_id)
                    interrupt_error = _follow_up_waiter_interrupt_error(terminal_state)
                    if interrupt_error is not None:
                        logger.info(
                            "[TeamHelpers] follow-up waiter ends by terminal state %s: "
                            "channel_id=%s session_id=%s request_id=%s",
                            terminal_state,
                            _resolve_channel_id(channel_id),
                            session_id,
                            rid,
                        )
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload=interrupt_error,
                            is_complete=False,
                        )
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=channel_id,
                    payload=None,
                    is_complete=True,
                )
                return

        if is_first_request:
            request_queue = await _start_team_stream_round(
                channel_id=channel_id,
                session_id=session_id,
                request_id=rid,
                team_manager=team_manager,
                team_name=team_name,
                team_spec=team_spec,
                query=query,
                hide_dm=hide_dm,
                debug=debug,
                source=first_request_source,
                sessions_root=sessions_root,
                explicit_skills=explicit_skills,
            )

        try:
            if _is_cron_request_id(rid) and request_queue is not None:
                cron_round_state = new_cron_team_round_state()
                async for event in _wait_for_cron_team_round_events(
                    request_queue=request_queue,
                    round_state=cron_round_state,
                    request_id=rid,
                    channel_id=channel_id,
                    session_id=session_id,
                ):
                    _cron_agent_ref, _cron_meta = _build_team_event_chunk_meta(event)
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=event,
                        agent_ref=_cron_agent_ref,
                        metadata=_cron_meta,
                        is_complete=False,
                    )
            else:
                # while 循环：仅 first-request 使用，依赖 stream_task 生命周期。
                # follow-up 已在上方 return，不再进入此循环。
                while team_manager.has_stream_task(session_id):
                    if request_queue is None:
                        break
                    try:
                        event = await asyncio.wait_for(request_queue.get(), timeout=0.1)
                        # ── 统一推导 (agent_ref, fan_out_targets) ──
                        _agent_ref, _metadata = _build_team_event_chunk_meta(event)
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload=event,
                            agent_ref=_agent_ref,
                            metadata=_metadata,
                            is_complete=False,
                        )
                    except asyncio.TimeoutError:
                        if not team_manager.has_stream_task(session_id):
                            break
                        continue
                # Drain any events that were enqueued by
                # _consume_stream_with_query but not yet read when the
                # has_stream_task loop exited.  This can happen when
                # _consume_stream_with_query's finally block calls
                # pop_stream_task (making has_stream_task return False)
                # in the same async frame that it broadcast
                # chat.processing_status / team.completed into
                # request_queue.  Without this drain, those events would
                # be lost and the frontend would never receive
                # is_complete=True.
                if request_queue is not None:
                    drained = 0
                    while True:
                        try:
                            event = request_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                        drained += 1
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload=event,
                            is_complete=False,
                        )
                    if drained:
                        logger.info(
                            "[TeamHelpers] drained remaining events after has_stream_task loop: "
                            "channel_id=%s session_id=%s request_id=%s drained=%s",
                            _resolve_channel_id(channel_id),
                            session_id,
                            rid,
                            drained,
                        )
        except asyncio.CancelledError:
            logger.info(
                "[TeamHelpers] event stream cancelled: channel_id=%s session_id=%s request_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
                rid,
            )
            raise
        except Exception as exc:
            logger.exception(
                "[TeamHelpers] event stream failed: channel_id=%s session_id=%s error=%s",
                _resolve_channel_id(channel_id),
                session_id,
                exc,
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=build_chat_error_event(
                    {"code": "team_internal_error"},
                    str(exc),
                ),
                is_complete=False,
            )

        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload=None,
            is_complete=True,
        )
        # 当前 stream 已结束，清除初始化标记，
        # 下次请求需重新创建 stream task（gate 在 stream 结束时已关闭）。
        team_manager.clear_session_initialized(session_id)
        logger.info(
            "[TeamHelpers] stream ended, cleared init marker: "
            "channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id), session_id,
        )
    finally:
        if request_queue is not None:
            team_manager.remove_waiter(session_id, rid)
            if not team_manager.has_waiters(session_id):
                logger.info(
                    "[TeamHelpers] cleared waiter set: session_id=%s",
                    session_id,
                )


def _attach_usage_speaker(event: dict[str, Any], chunk: Any) -> None:
    """把用量帧标到产出它的成员，合并器才能先刷出这个人还攒着的正文。"""
    if _is_teammate_output(chunk):
        event["role"] = TeamRole.TEAMMATE.value
    elif _is_leader_output(chunk):
        event["role"] = TeamRole.LEADER.value
    member_name = _resolve_chunk_member_name(event, chunk)
    if member_name:
        event["member_name"] = member_name


def _extract_team_usage_metadata(chunk: Any) -> dict[str, Any] | None:
    payload = getattr(chunk, "payload", None)
    if not isinstance(payload, dict):
        return None
    metadata = payload.get("metadata", payload)
    if not isinstance(metadata, dict):
        return None
    usage_metadata = metadata.get("usage_metadata", metadata)
    return usage_metadata if isinstance(usage_metadata, dict) else None


async def _consume_stream_with_query(
    channel_id: str | None,
    session_id: str,
    team_spec: Any,
    initial_query: str,
    *,
    round_id: int,
    envs: dict[str, Any] | None = None,
    sessions_root: str | Path | None = None,
    explicit_skills: Sequence[str] | None = None,
) -> None:
    """Consume the team stream in the background and broadcast parsed events."""
    _envs = envs or {}
    hide_dm: bool = bool(_envs.get("hide_dm", False))
    received_chunks = 0
    first_model_output_at: float | None = None
    emitted_ask_user_request_ids: set[str] = set()
    # request_id -> resend task; armed when a chat.ask_user_question card is
    # broadcast, cancelled on any progress chunk or stream exit
    pending_ask_user_resends: dict[str, asyncio.Task] = {}
    team_stream: Any = None
    delta_coalescer = _TeamDeltaCoalescer()
    # Reset the team-events flag at the start of a new round so chat.final
    # can correctly determine whether the team is active.
    tm_ = get_team_manager(channel_id)
    tm_.reset_seen_team_events(session_id)
    tm_.reset_round_complete(session_id)
    tm_.reset_workflow_completed(session_id)
    try:
        logger.info(
            "[TeamHelpers] stream started: channel_id=%s session_id=%s round_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
            round_id,
        )
        # Broadcast a round-start signal so the frontend can mark the
        # current conversation turn as "processing" before any chunks
        # arrive.  Pairs with ``chat.processing_status(is_complete=True)`` on completion.
        _broadcast_event(
            channel_id,
            session_id,
            {
                "event_type": "chat.processing_status",
                "session_id": session_id,
                "rid": round_id,
                "is_processing": True,
                "is_complete": False,
            },
        )
        stream_trace_enabled = bool(
            _envs.get(_STREAM_TRACE_ENV_KEY) or os.environ.get(_STREAM_TRACE_ENV_KEY)
        )
        lg: TeamStreamLogger | None = None
        if stream_trace_enabled:
            traces_dir = get_agent_teams_home() / "traces"
            traces_dir.mkdir(parents=True, exist_ok=True)
            lg = TeamStreamLogger(file_path=str(traces_dir / f"dump-team-{session_id}.txt"))
        # Last stop before the message enters the team runner streaming path.
        server_logger.info(
            "[AgentServer] team message entering runner streaming: channel_id=%s session_id=%s"
            " round_id=%s query=%s",
            _resolve_channel_id(channel_id),
            session_id,
            round_id,
            _safe_query_preview(initial_query),
        )
        runner_entered_at = time.monotonic()
        await _await_runner_pool_release(str(getattr(team_spec, "team_name", "") or ""), session_id)
        # Default chain is exactly ``{"query": ...}``. Only a trusted, explicit
        # Skill selection for this round adds the extra key.
        team_inputs: dict[str, Any] = {"query": initial_query}
        normalized_explicit_skills = normalize_explicit_skills(explicit_skills)
        if normalized_explicit_skills:
            team_inputs["explicit_skills"] = list(normalized_explicit_skills)
        team_stream = _run_agent_team_streaming(
            agent_team=team_spec,
            inputs=team_inputs,
            session=session_id,
            envs=envs,
            stream_logger=lg,
            background_task_controller=get_background_task_controller(session_id),
        )
        async for chunk in team_stream:
            if not tm_.owns_stream_task(session_id, asyncio.current_task()):
                break
            received_chunks += 1
            # Any progress chunk means the interaction was answered (or the
            # round moved on) — stop resending outstanding question cards.
            if pending_ask_user_resends and getattr(chunk, "type", None) in _TEAM_PROGRESS_CHUNK_TYPES:
                _cancel_ask_user_resends(pending_ask_user_resends)
            # First event of any kind from the runner — usually a framework
            # control event (team.runtime_ready and friends), not model output.
            # It marks how long team startup took before the stream came alive.
            if received_chunks == 1:
                server_logger.info(
                    "[AgentServer] team runner streaming first event: channel_id=%s session_id=%s"
                    " round_id=%s elapsed_ms=%.1f role=%s type=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    round_id,
                    (time.monotonic() - runner_entered_at) * 1000,
                    getattr(chunk, "role", None),
                    getattr(chunk, "type", None),
                )
            # 诊断：每 30 个 chunk 或首个 chunk 时打印进度
            if received_chunks == 1 or received_chunks % 30 == 0:
                _role = getattr(chunk, "role", None)
                logger.info(
                    "[TeamHelpers] stream progress: channel_id=%s session_id=%s"
                    " received=%s role=%s type=%s",
                    _resolve_channel_id(channel_id), session_id,
                    received_chunks, _role, getattr(chunk, "type", None),
                )
            if getattr(chunk, "type", None) == "llm_usage":
                usage_metadata = _extract_team_usage_metadata(chunk)
                if usage_metadata is not None:
                    usage_event: dict[str, Any] = {
                        "event_type": "chat.usage_metadata",
                        "metadata": {"usage_metadata": usage_metadata},
                        "session_id": session_id,
                        "rid": round_id,
                    }
                    # The runner tags tool usage with the owning member's role too.
                    # Preserve its scope so consumers cannot mistake it for that member's main model.
                    usage_sources = (chunk.payload, chunk.payload.get("metadata"))
                    for key in ("plan_name", "task_id", "stream_source_id"):
                        for source in usage_sources:
                            if isinstance(source, dict) and source.get(key):
                                usage_event["metadata"][key] = source[key]
                                break
                    _attach_usage_speaker(usage_event, chunk)
                    await delta_coalescer.submit(channel_id, session_id, usage_event)
                continue
            # Delivery terminal results are team-level events: they are not
            # leader/teammate content, but must reach the frontend/collectors
            # even when teammate frames are hidden.
            is_delivery_result = _is_delivery_result_chunk(chunk)
            is_leader = _is_leader_output(chunk)
            is_teammate = _is_teammate_output(chunk) and not is_delivery_result
            if not is_leader and not is_teammate and not is_delivery_result:
                if received_chunks <= 3:
                    logger.info(
                        "[TeamHelpers] stream chunk filtered (non-leader/non-teammate):"
                        " session_id=%s role=%s type=%s",
                        session_id, getattr(chunk, "role", None), getattr(chunk, "type", None),
                    )
                continue
            # Optional: filter out all non-leader frames so the frontend only
            # sees leader output. Leader-level control events
            # (team.runtime_ready / team.completed) are kept because
            # _is_leader_output returns True.
            if _team_hide_teammate_enabled() and not is_leader and not is_delivery_result:
                continue
            parsed = _parse_team_stream_chunk(chunk)
            if parsed is not None:
                # Time to first token: the first frame actually produced by a
                # model (reasoning counts — on a thinking model it comes first).
                if first_model_output_at is None and parsed.get("event_type") in _MODEL_OUTPUT_EVENT_TYPES:
                    first_model_output_at = time.monotonic()
                    server_logger.info(
                        "[AgentServer] team runner first model output: channel_id=%s session_id=%s"
                        " round_id=%s elapsed_ms=%.1f received=%s event_type=%s role=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        round_id,
                        (first_model_output_at - runner_entered_at) * 1000,
                        received_chunks,
                        parsed.get("event_type"),
                        parsed.get("role") or getattr(chunk, "role", None),
                    )
                if _is_duplicate_ask_user_question(parsed, emitted_ask_user_request_ids):
                    continue
                # Skip non-leader __interaction__ (permission ASK) — approval
                # is routed internally via the leader; only leader
                # interactions are forwarded to the frontend.
                if not is_leader and parsed.get("event_type") == "chat.ask_user_question":
                    continue
                parsed["rid"] = round_id
                if is_delivery_result:
                    # Keep the delivery event role-free (team-level) and pin
                    # the owning session so collectors can correlate it.
                    parsed.setdefault("session_id", session_id)
                elif is_teammate:
                    parsed = _enrich_teammate_event(parsed, chunk)
                elif is_leader:
                    # 标记 role=leader，使 _build_logical_targets() 走 godview 兜底
                    # （leader 不在 _ROLE_FANOUT 中，落到 [godview]）。
                    parsed = _enrich_leader_event(parsed, chunk)
                parsed = _truncate_team_tool_result_event(parsed)
                if parsed.get("event_type") == "chat.ask_user_question":
                    # 透传事件默认不带 session_id；relay 桥接提问/审批回答时
                    # 依赖它定位本 session，缺失会退化为哈希兜底、把回答寄到
                    # 不存在的会话（见 relay-claw docs/architecture/
                    # team-ask-user-question-lost-answer-analysis.md）。
                    parsed.setdefault("session_id", session_id)
                    # arm the resend watchdog so a lost or
                    # unrendered card cannot deadlock the round silently.
                    _arm_ask_user_resend(
                        pending_ask_user_resends,
                        channel_id,
                        session_id,
                        parsed,
                    )
                if parsed.get("event_type") == "team.runtime_ready":
                    ready_team_name = str(parsed.get("team_name") or team_spec.team_name)
                    activation_kind = str(parsed.get("activation_kind") or "").strip()
                    sync_team_identity_metadata(
                        channel_id=channel_id,
                        session_id=session_id,
                        mode="team",
                        ready_team_name=ready_team_name,
                        activation_kind=activation_kind,
                        sessions_root=sessions_root,
                    )
                    tm = get_team_manager(channel_id)
                    tm.commit_runtime_ready(session_id, ready_team_name)
                    await tm.attach_distributed_hooks_for_runner_runtime(
                        team_name=ready_team_name,
                        session_id=session_id,
                        channel_id=channel_id,
                    )
                    await ensure_monitor_handlers_for_active_runtime(
                        channel_id,
                        session_id,
                        ready_team_name,
                        options=TeamMonitorAttachOptions(
                            hide_dm=hide_dm,
                            enable_swarmflow=bool(
                                getattr(team_spec, "enable_swarmflow", False)
                            ),
                            sessions_root=sessions_root,
                        ),
                    )
                    ensure_team_evolution_watcher(
                        channel_id,
                        session_id,
                        source="runtime_ready",
                    )
                    # D12: team.runtime_ready 时 monitor_handler 刚 ensure,广播当前任务板——
                    # 续跑重启 _consume_stream_with_query(round N)时,Run A 中断清理已 pop 旧
                    # monitor_handler,此处重新 ensure;内核板仍含 Run A 的 tasks(persisted)
                    # → 广播给 relay 累加器,panorama 在 team.runtime_ready 即展示历史任务。
                    # monitor_handler None 时 no-op;与结尾/续跑路径快照 onTask 按 taskId 去重幂等。
                    await _broadcast_team_state_snapshot(channel_id, session_id)
                elif parsed.get("event_type") == "team.interact.failed":
                    reason = str(parsed.get("reason") or "").strip()
                    error_msg = _INTERACT_REASON_ERROR_MAP.get(
                        reason,
                        "Failed to send message, please try again later",
                    )
                    logger.warning(
                        "[TeamHelpers] initial team interact failed: "
                        "channel_id=%s session_id=%s reason=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        reason,
                    )
                    await delta_coalescer.flush_all(channel_id, session_id)
                    _broadcast_event(
                        channel_id,
                        session_id,
                        {
                            "event_type": "chat.error",
                            "code": "team_interact_failed",
                            "error": error_msg,
                            "reason": reason,
                            "session_id": session_id,
                            "rid": round_id,
                        },
                    )
                    _broadcast_event(
                        channel_id,
                        session_id,
                        {
                            "event_type": "chat.processing_status",
                            "session_id": session_id,
                            "rid": round_id,
                            "is_processing": False,
                            "is_complete": True,
                        },
                    )
                    continue
                elif parsed.get("event_type") == "team.completed":
                    # Team completed this round — broadcast a single
                    # round-complete signal that also carries team stats,
                    # deduped per round via claim_round_complete so this poll
                    # path and the leader chat.final edge path together emit
                    # exactly one is_complete frame per round.
                    tm_ = get_team_manager(channel_id)
                    if tm_.claim_round_complete(session_id):
                        await delta_coalescer.flush_all(channel_id, session_id)
                        _broadcast_event(
                            channel_id,
                            session_id,
                            {
                                "event_type": "chat.processing_status",
                                "session_id": session_id,
                                "rid": round_id,
                                "is_processing": False,
                                "is_complete": True,
                                "member_count": parsed.get("member_count"),
                                "task_count": parsed.get("task_count"),
                            },
                        )
                    continue
                elif parsed.get("event_type") == "chat.error":
                    await delta_coalescer.submit(channel_id, session_id, parsed)
                    if is_leader:
                        _broadcast_event(
                            channel_id,
                            session_id,
                            {
                                "event_type": "chat.final",
                                "content": "",
                                "session_id": session_id,
                                "rid": round_id,
                            },
                        )
                        # Leader 失败是本轮终态。继续阻塞在上游 outputs() 上时
                        # finally 不跑，客户端等不到 WS is_complete。
                        break
                    continue
                # chat.final: if team events (team.member / team.task /
                # workflow.updated) have already been broadcast (tracked
                # via TeamManager.seen_team_events), the team is still
                # running — suppress chat.final so the frontend does not
                # prematurely set isProcessing=false.  Exception: once the
                # workflow has completed (workflow_completed=True), chat.final
                # is no longer suppressed and serves as the normal
                # end-of-round signal.  In non-swarmflow mode,
                # workflow_completed stays False so the original behavior
                # is preserved.
                if parsed.get("event_type") == "chat.final":
                    # Deliver the final content before announcing that the
                    # round is complete. Clients may stop consuming the stream
                    # as soon as processing_status(False) arrives.
                    await delta_coalescer.submit(channel_id, session_id, parsed)
                    if is_leader and await _finish_round_if_settled(
                        channel_id, session_id, round_id,
                        reason="leader chat.final",
                        stream_task=asyncio.current_task(),
                        delta_coalescer=delta_coalescer,
                    ):
                        break
                    continue
                await delta_coalescer.submit(channel_id, session_id, parsed)
                # member-settle edge (leader-only): when a member transitions to
                # a settled status, re-evaluate settle and close the stream if
                # the round is settled — without waiting for a second leader
                # chat.final (the 10:41 incident case: leader final arrived
                # while members were still busy, so the stream hung).
                if is_leader:
                    evt = parsed.get("event") or {}
                    new_status = str(evt.get("new_status") or "")
                    if new_status in _TEAM_MEMBER_SETTLED_STATUSES:
                        if await _finish_round_if_settled(
                            channel_id, session_id, round_id,
                            reason=f"member {evt.get('member_id')} -> {new_status}",
                            stream_task=asyncio.current_task(),
                            delta_coalescer=delta_coalescer,
                        ):
                            break

        # Round over — no resends should outlive the stream loop.
        _cancel_ask_user_resends(pending_ask_user_resends)
        # If stream ended without any chunks, broadcast an error event
        if received_chunks == 0 and tm_.owns_stream_task(session_id, asyncio.current_task()):
            logger.warning(
                "[TeamHelpers] stream ended with no output: channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            _broadcast_event(
                channel_id,
                session_id,
                {
                    "event_type": "chat.error",
                    "code": "team_stream_error",
                    "error": "Team stream ended with no output (possible pool/DB inconsistency or internal error)",
                    "session_id": session_id,
                },
            )
        else:
            logger.info(
                "[TeamHelpers] stream ended: channel_id=%s session_id=%s chunks=%s",
                _resolve_channel_id(channel_id),
                session_id,
                received_chunks,
            )
    except asyncio.CancelledError:
        _cancel_ask_user_resends(pending_ask_user_resends)
        logger.info(
            "[TeamHelpers] stream cancelled: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        raise
    except Exception as exc:
        _cancel_ask_user_resends(pending_ask_user_resends)
        logger.error(
            "[TeamHelpers] stream failed: channel_id=%s session_id=%s error=%s",
            _resolve_channel_id(channel_id),
            session_id,
            exc,
            exc_info=True,
        )
        if not tm_.owns_stream_task(session_id, asyncio.current_task()):
            return
        _broadcast_event(
            channel_id,
            session_id,
            {
                "event_type": "chat.error",
                "code": "team_stream_error",
                "error": str(exc),
                "session_id": session_id,
            },
        )
    finally:
        if tm_.owns_stream_task(session_id, asyncio.current_task()):
            await delta_coalescer.flush_all(channel_id, session_id)
        # aclose 成功才表示 runner 已 finalize：persistent 团队已 pause、gate 已关。
        # 只取消请求协程时不会进这个 finally，标记保留，下一句仍走 interact。
        aclose_ok = False
        if team_stream is not None:
            stream_aclose = getattr(team_stream, "aclose", None)
            if callable(stream_aclose):
                try:
                    aclose_t0 = time.perf_counter()
                    await stream_aclose()
                    logger.info(
                        "[TeamHelpers] lifecycle_timing finalize stream_aclose duration_ms=%.0f",
                        (time.perf_counter() - aclose_t0) * 1000,
                    )
                    aclose_ok = True
                except Exception:
                    logger.debug(
                        "[TeamHelpers] team stream aclose failed: session_id=%s",
                        session_id,
                        exc_info=True,
                    )
        # Flush & close the stream trace logger if one was opened.
        if lg is not None:
            try:
                lg.flush()
            except Exception as e:
                logger.warning(f"TeamStreamLogger flush failed, error is {e}")
        # Closing the old generator may finish after a newer stream was registered.
        if tm_.owns_stream_task(session_id, asyncio.current_task()):
            # Broadcast team.completed so cron round watchers (both the agent
            # adapter's _wait_for_cron_team_round_events and the cron scheduler's
            # own round_state) can finalise even when the team stream ended
            # without producing workflow.updated/chat.final/team.completed events.
            # Before broadcasting team.completed, broadcast a snapshot of all
            # member and task statuses so the frontend receives the final state
            # even when monitor events arrive after the has_stream_task loop exits.
            await _broadcast_team_state_snapshot(channel_id, session_id, stream_task=asyncio.current_task())
            if tm_.owns_stream_task(session_id, asyncio.current_task()):
                try:
                    _broadcast_event(
                        channel_id,
                        session_id,
                        {
                            "event_type": "team.completed",
                            "session_id": session_id,
                        },
                    )
                except Exception:
                    logger.debug(
                        "[TeamHelpers] failed to broadcast team.completed on stream end: "
                        "session_id=%s",
                        session_id,
                    )
                team_manager = get_team_manager(channel_id)
                team_manager.clear_pending_runtime(session_id)
                clear_active_runtime = getattr(team_manager, "clear_active_runtime", None)
                if callable(clear_active_runtime):
                    clear_active_runtime(session_id)
                team_manager.pop_stream_task(session_id)
                if aclose_ok:
                    team_manager.clear_session_initialized(session_id)


async def _read_delivery_snapshot(team_id: str, session_id: str, task_id: str) -> dict | None:
    if not team_id or not task_id:
        return None
    try:
        from openjiuwen.agent_teams.delivery.panorama import delivery_snapshot
        from openjiuwen.agent_teams.delivery.store import DeliveryStore
        from openjiuwen.agent_teams.paths import team_workspace_dir

        store = DeliveryStore(team_workspace_dir(team_id) / "delivery")
        return await asyncio.to_thread(delivery_snapshot, store, team_id, session_id, task_id)
    except Exception:
        logger.warning("Could not project delivery for task %s", task_id, exc_info=True)
        return None


async def _consume_delivery_events(channel_id, session_id, handler):
    """Attach durable progress to the existing task, with no inferred task status."""
    async for message in handler.delivery_events():
        try:
            task_id = message.payload["task_id"]
            team_id = handler.team_id
            delivery = await _read_delivery_snapshot(team_id, session_id, task_id)
            if not delivery:
                continue
            event = {
                "event_type": "team.task",
                "session_id": session_id,
                "event": {"type": "team.task.delivery", "team_id": team_id, "task_id": task_id,
                          "assignee": delivery["writer"], "delivery": delivery},
            }
            _broadcast_event(channel_id, session_id, event)
            if message.event_type == DELIVERY_RESULT_EVENT_TYPE and delivery.get("outcome"):
                result = format_delivery_result(message.payload, session_id=session_id)
                _broadcast_event(channel_id, session_id, result)
        except Exception:
            logger.warning("Could not forward delivery event", exc_info=True)


async def _consume_monitor_events(
    channel_id: str | None,
    session_id: str,
    monitor_handler: TeamMonitorHandler,
) -> None:
    """Consume monitor events in the background and broadcast them."""
    delivery_task = None
    if callable(getattr(type(monitor_handler), "delivery_events", None)):
        delivery_task = asyncio.create_task(_consume_delivery_events(channel_id, session_id, monitor_handler))
    try:
        logger.info(
            "[TeamHelpers] monitor event loop started: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        async for event in monitor_handler.events():
            _persist_team_history_event(channel_id, session_id, event)
            _broadcast_event(channel_id, session_id, event)

        logger.info(
            "[TeamHelpers] monitor event loop ended: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
    except asyncio.CancelledError:
        logger.info(
            "[TeamHelpers] monitor event loop cancelled: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        raise
    except Exception as exc:
        logger.error(
            "[TeamHelpers] monitor event loop failed: channel_id=%s session_id=%s error=%s",
            _resolve_channel_id(channel_id),
            session_id,
            exc,
        )
    finally:
        if delivery_task is not None:
            delivery_task.cancel()
            await asyncio.gather(delivery_task, return_exceptions=True)


# --- swarmflow workflow.updated → web team.member / team.task conversion ---
#
# TUI 前端能原生渲染 ``workflow.updated``（workflow 面板），但 web 前端只订阅
# ``team.member`` / ``team.task``。当 web 端触发 swarmflow 时，把每个 worker 的状态
# 转成 teammate 事件、把每个 phase 转成 task 事件，从而复用现有前端渲染。
#
# member_id / task_id 均以 run_id 前缀做命名空间，避免与真实 teammate/task 冲突。

# swarmflow phase status -> (web team.task event type, authoritative TeamTaskStatus).
# The status is resolved here (server-side) so the web frontend consumes it
# directly, consistent with TeamMonitorHandler's convergence. The event ``type``
# only drives the activity-log label; ``status`` alone decides the board column.
_WF_PHASE_STATUS_TO_TASK: dict[str, tuple[str, str]] = {
    "planned": ("team.task.created", "pending"),
    "running": ("team.task.claimed", "in_progress"),
    "completed": ("team.task.completed", "completed"),
    "failed": ("team.task.cancelled", "cancelled"),
    "stopped": ("team.task.cancelled", "cancelled"),
}


def _team_event_envelope(
    category: str, session_id: str, event: dict[str, Any]
) -> dict[str, Any]:
    """Wrap an inner team event dict in the standard broadcast envelope."""
    return {"event_type": category, "session_id": session_id, "event": event}


def _workflow_updated_to_team_events(
    event: dict[str, Any],
    session_id: str,
    seen_phase: dict[str, str],
    seen_agent: dict[str, str],
    spawned_members: set[str],
) -> list[dict[str, Any]]:
    """Convert one ``workflow.updated`` event into web ``team.member`` / ``team.task`` events.

    Each swarmflow phase becomes a ``team.task`` and each worker (agent) becomes a
    ``team.member``. Only status *changes* produce events — the ``workflow.updated``
    delta repeatedly re-includes a running phase (once per agent that starts inside
    it), so ``seen_phase`` / ``seen_agent`` dedup by last-observed status.
    """
    if event.get("event_type") != "workflow.updated":
        return []

    wf = event.get("workflow") or {}
    run_id = str(wf.get("id") or "")
    team_id = str(wf.get("name") or run_id or "swarmflow")
    if not run_id:
        return []

    out: list[dict[str, Any]] = []

    for phase in wf.get("phases", []) or []:
        phase_id = phase.get("id")
        status = phase.get("status")
        if not phase_id or not status:
            continue
        task_id = f"{run_id}:{phase_id}"
        if seen_phase.get(task_id) != status:
            seen_phase[task_id] = status
            mapping = _WF_PHASE_STATUS_TO_TASK.get(status)
            if mapping is not None:
                task_type, task_status = mapping
                out.append(
                    _team_event_envelope(
                        "team.task",
                        session_id,
                        {
                            "type": task_type,
                            "team_id": team_id,
                            "task_id": task_id,
                            "title": phase.get("name") or phase_id,
                            "status": task_status,
                        },
                    )
                )

        for agent in phase.get("agents", []) or []:
            agent_id = agent.get("id")
            agent_status = agent.get("status")
            if not agent_id or not agent_status:
                continue
            member_id = f"{run_id}:{agent_id}"

            # First sighting of a worker → spawn it before any status change, even
            # when we first see it already terminal (missed the running delta).
            if member_id not in spawned_members:
                spawned_members.add(member_id)
                seen_agent[member_id] = "running"
                out.append(
                    _team_event_envelope(
                        "team.member",
                        session_id,
                        {
                            "type": "team.member.spawned",
                            "team_id": team_id,
                            "member_id": member_id,
                            "name": agent.get("name") or agent_id,
                            "status": "busy",
                        },
                    )
                )

            if seen_agent.get(member_id) != agent_status:
                old_status = seen_agent.get(member_id, "busy")
                seen_agent[member_id] = agent_status
                if agent_status != "running":
                    out.append(
                        _team_event_envelope(
                            "team.member",
                            session_id,
                            {
                                "type": "team.member.status_changed",
                                "team_id": team_id,
                                "member_id": member_id,
                                "old_status": old_status,
                                "new_status": agent_status,
                            },
                        )
                    )

    return out


async def _consume_workflow_events(
    channel_id: str | None,
    session_id: str,
    workflow_handler: WorkflowMonitorHandler,
) -> None:
    """Consume workflow events in the background and broadcast them.

    TUI keeps the native ``workflow.updated`` stream. Every other channel (web)
    gets the events translated into ``team.member`` / ``team.task`` so the
    existing web frontend can render swarmflow workers/phases.
    """
    is_tui = _resolve_channel_id(channel_id) == "tui"
    # Dedup tables live on the handler (session-scoped), not as locals: the
    # consumer task ends when the handler stops and a new task starts on wake /
    # remount. Resume relaunches replay the cached prefix; per-loop tables would
    # re-emit and double-count finished work on the web task board.
    seen_phase = workflow_handler.seen_phase
    seen_agent = workflow_handler.seen_agent
    spawned_members = workflow_handler.spawned_members
    try:
        logger.info(
            "[TeamHelpers] workflow event loop started: channel_id=%s session_id=%s is_tui=%s",
            _resolve_channel_id(channel_id),
            session_id,
            is_tui,
        )
        async for event in workflow_handler.events():
            # WF_DBG: 维测日志 — 广播前打印事件关键字段
            wf = event.get("workflow", {})
            logger.info(
                "[WF_DBG _consume_workflow_events] broadcast: "
                "channel_id=%s session_id=%s event_type=%s "
                "workflow_id=%s workflow_name=%s status=%s "
                "phases_count=%d agent_count=%d completed_agent_count=%d",
                _resolve_channel_id(channel_id),
                session_id,
                event.get("event_type", ""),
                wf.get("id", ""),
                wf.get("name", ""),
                wf.get("status", ""),
                len(wf.get("phases", [])),
                wf.get("agent_count", 0),
                wf.get("completed_agent_count", 0),
            )
            if is_tui:
                _broadcast_event(channel_id, session_id, event)
                # Check terminal status for TUI path too
                wf_status = (wf.get("status") or "").strip()
                if wf_status in ("completed", "failed", "stopped"):
                    logger.info(
                        "[TeamHelpers] workflow terminal: channel_id=%s session_id=%s wf_status=%s",
                        _resolve_channel_id(channel_id), session_id, wf_status,
                    )
                    get_team_manager(channel_id).mark_workflow_completed(session_id)
                continue
            for team_ev in _workflow_updated_to_team_events(
                event, session_id, seen_phase, seen_agent, spawned_members
            ):
                _persist_team_history_event(channel_id, session_id, team_ev)
                _broadcast_event(channel_id, session_id, team_ev)
            # When the workflow reaches a terminal status, mark
            # workflow_completed and broadcast chat.processing_status
            # so the frontend transitions out of the processing state.
            wf_status = (wf.get("status") or "").strip()
            if wf_status in ("completed", "failed", "stopped"):
                logger.info(
                    "[TeamHelpers] workflow terminal: channel_id=%s session_id=%s wf_status=%s",
                    _resolve_channel_id(channel_id), session_id, wf_status,
                )
                get_team_manager(channel_id).mark_workflow_completed(session_id)
        logger.info(
            "[TeamHelpers] workflow event loop ended: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
    except asyncio.CancelledError:
        logger.debug(
            "[TeamHelpers] workflow event loop cancelled: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        raise
    except Exception as exc:
        logger.error(
            "[TeamHelpers] workflow event loop failed: channel_id=%s session_id=%s error=%s",
            _resolve_channel_id(channel_id),
            session_id,
            exc,
        )


def _persist_team_history_event(
    channel_id: str | None,
    session_id: str,
    event: dict[str, Any],
) -> None:
    """Persist team monitor events required by team.history.get panel restore."""
    evt_type = event.get("event_type")
    if evt_type not in {"team.member", "team.task"}:
        return

    payload = event.get("event")
    if not isinstance(payload, dict):
        return

    request_key = ""
    if evt_type == "team.member":
        member_event_type = str(payload.get("type") or "").strip()
        if member_event_type not in {
            "team.member.spawned",
            "team.member.restarted",
            "team.member.status_changed",
            "team.member.shutdown",
        }:
            return
        member_id = str(payload.get("member_id") or "").strip()
        if not member_id:
            return
        if (
            member_event_type == "team.member.status_changed"
            and not str(payload.get("new_status") or "").strip()
        ):
            return
        request_key = f"{member_id}-{member_event_type.rsplit('.', 1)[-1]}"
    else:
        task_id = str(payload.get("task_id") or payload.get("id") or "").strip()
        if not task_id:
            return
        request_key = task_id

    timestamp = time.time()
    append_history_record(
        session_id=session_id,
        request_id=f"{evt_type}-{request_key}-{int(timestamp * 1000)}",
        channel_id=_resolve_channel_id(channel_id),
        role="assistant",
        content="",
        timestamp=timestamp,
        event_type=evt_type,
        extra={
            "session_id": session_id,
            "event": dict(payload),
        },
        mode="team",
    )


def _on_team_watcher_done(task: asyncio.Task) -> None:
    """Callback when a team evolution monitor task completes."""
    channel_id = getattr(task, "_team_channel_id", None)
    session_id = getattr(task, "_team_session_id", None)
    if isinstance(session_id, str):
        get_team_manager(channel_id).pop_team_evolution_watcher(session_id)

    if task.cancelled():
        return

    exc = task.exception()
    if exc is not None:
        logger.warning("[TeamHelpers] evolution monitor task exception: %s", exc)


async def _watch_team_evolution_and_push(
    channel_id: str | None,
    session_id: str,
    rail: Any,
) -> None:
    """Monitor TeamSkillEvolutionRail and push stable status/approval events for every evolution cycle."""
    from jiuwenswarm.server.gateway_push import WebSocketGatewayPushTransport

    push_context = EvolutionPushContext(
        transport=WebSocketGatewayPushTransport(),
        channel_id=channel_id,
        session_id=session_id,
    )
    seen_request_ids: set[str] = set()
    closed_request_ids: set[str] = set()
    fallback_cycle_index = 0
    active_cycle_request_id: str | None = None

    async def _cleanup_evolution_rail(*, cancel: bool = True) -> None:
        try:
            if cancel:
                cancel_fn = getattr(rail, "cancel_pending_evolution", None)
                if cancel_fn is not None:
                    result = cancel_fn()
                    if asyncio.iscoroutine(result):
                        await result
                    return
            cleanup = getattr(rail, "cleanup_background_tasks", None)
            if cleanup is None:
                return
            result = cleanup()
            if asyncio.iscoroutine(result):
                await result
        except Exception as exc:
            logger.warning(
                "[TeamHelpers] evolution cleanup failed: session_id=%s error=%s",
                session_id,
                exc,
            )

    async def _push_cycle_start(
        request_id: str,
        progress_statuses: list[EvolutionProgressStatus],
    ) -> bool:
        if request_id in closed_request_ids:
            return False
        request_progress = progress_for_request(progress_statuses, request_id)
        first_progress = request_progress[0] if request_progress else None
        await push_evolution_status(
            push_context,
            build_evolution_status_update(
                request_id=request_id,
                status="start",
                stage=first_progress.stage if first_progress else TEAM_EVOLUTION_START_STAGE,
                message=(
                    first_progress.message
                    if first_progress
                    else TEAM_EVOLUTION_START_MESSAGE
                ),
            ),
            build_server_push_message,
        )
        return True

    try:
        last_event_at = time.monotonic()
        event_timeout_sec = resolve_evolution_event_timeout_sec(
            rail,
            fallback_sec=TEAM_EVOLUTION_EVENT_TIMEOUT_SEC,
        )
        while True:
            events = await rail.drain_pending_approval_events(wait=False) or []
            if not events:
                if active_cycle_request_id is not None:
                    idle_for = time.monotonic() - last_event_at
                    if idle_for >= event_timeout_sec:
                        logger.warning(
                            "[TeamHelpers] evolution monitor timed out: session_id=%s "
                            "request_id=%s idle_for=%.1fs",
                            session_id,
                            active_cycle_request_id,
                            idle_for,
                        )
                        await push_evolution_status(
                            push_context,
                            build_evolution_status_update(
                                request_id=active_cycle_request_id,
                                status="end",
                                stage=TEAM_EVOLUTION_HIDDEN_STAGE,
                                message=(
                                    "Team skill evolution analysis timed out after "
                                    f"{event_timeout_sec:.0f}s without host events"
                                ),
                            ),
                            build_server_push_message,
                        )
                        await _cleanup_evolution_rail()
                        return
                await asyncio.sleep(TEAM_EVOLUTION_IDLE_SLEEP_SEC)
                continue
            last_event_at = time.monotonic()

            await broadcast_evolution_progress(
                channel_id,
                session_id,
                events,
                parse_stream_chunk=_parse_team_stream_chunk,
                broadcast_event=_broadcast_event,
            )

            grouped_approvals, _ = _group_team_evolution_approvals(session_id, events)
            outcomes = [
                evolution_outcome_from_event(evt)
                for evt in events
                if is_evolution_outcome_event(evt)
            ]
            terminal_progress = terminal_progress_from_events(events)
            visible_progress_statuses = visible_evolution_progress_from_events(events)
            just_started = False

            if active_cycle_request_id is None:
                first_request_id = next(iter(grouped_approvals), None)
                if first_request_id is None:
                    for progress_status in visible_progress_statuses:
                        if progress_status.request_id:
                            first_request_id = progress_status.request_id
                            break
                if first_request_id is None:
                    for evt in events:
                        if evolution_progress_status_from_event(evt) is not None:
                            continue
                        request_id = extract_evolution_request_id(evt)
                        if request_id:
                            first_request_id = request_id
                            break
                if first_request_id is None:
                    for terminal_request_id, terminal in terminal_progress:
                        if (
                            terminal_request_id
                            or terminal_stage(terminal)
                            not in TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES
                        ):
                            first_request_id = terminal_request_id
                            break
                if first_request_id is None:
                    if any(
                        progress_status.request_id is None
                        for progress_status in visible_progress_statuses
                    ):
                        fallback_cycle_index += 1
                        first_request_id = make_team_evolution_cycle_request_id(
                            session_id,
                            fallback_cycle_index,
                        )
                    elif any(
                        terminal_request_id is None
                        and terminal_stage(terminal)
                        not in TEAM_EVOLUTION_HIDDEN_TERMINAL_STAGES
                        for terminal_request_id, terminal in terminal_progress
                    ):
                        fallback_cycle_index += 1
                        first_request_id = make_team_evolution_cycle_request_id(
                            session_id,
                            fallback_cycle_index,
                        )
                    else:
                        continue
                if await _push_cycle_start(first_request_id, visible_progress_statuses):
                    active_cycle_request_id = first_request_id
                    just_started = True

            if active_cycle_request_id is None:
                continue

            active_progress_statuses = progress_for_request(
                visible_progress_statuses,
                active_cycle_request_id,
            )
            progress_statuses_to_push = (
                active_progress_statuses[1:]
                if just_started
                else active_progress_statuses
            )
            for progress_status in progress_statuses_to_push:
                if progress_status.terminal:
                    continue
                await push_evolution_status(
                    push_context,
                    build_evolution_status_update(
                        request_id=active_cycle_request_id,
                        status="progress",
                        stage=progress_status.stage,
                        message=progress_status.message,
                    ),
                    build_server_push_message,
                )

            for request_id, approval_events in grouped_approvals.items():
                if request_id in closed_request_ids:
                    continue
                if active_cycle_request_id != request_id:
                    if not await _push_cycle_start(request_id, visible_progress_statuses):
                        continue
                    active_cycle_request_id = request_id
                if request_id in seen_request_ids:
                    logger.debug(
                        "[TeamHelpers] skip duplicated team evolution approval batch: session_id=%s request_id=%s",
                        session_id,
                        request_id,
                    )
                    continue
                seen_request_ids.add(request_id)
                for evt in approval_events:
                    try:
                        await push_evolution_event(
                            push_context,
                            request_id,
                            evt,
                            build_server_push_message,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[TeamHelpers] push approval failed for request_id=%s event_type=%s error=%s",
                            request_id,
                            event_type(evt) or "unknown",
                            exc,
                        )
                await push_evolution_status(
                    push_context,
                    build_evolution_status_update(
                        request_id=request_id,
                        status="end",
                        stage="approval_required",
                        message="Team skill evolution proposal is awaiting approval",
                    ),
                    build_server_push_message,
                )
                closed_request_ids.add(request_id)
                active_cycle_request_id = None

            terminal = None
            if outcomes:
                outcome = outcomes[-1]
                terminal = {
                    "status": str(outcome.get("status") or "completed"),
                    "stage": str(outcome.get("status") or "completed"),
                    "message": str(outcome.get("message") or ""),
                }
            elif terminal_progress:
                for terminal_request_id, candidate_terminal in terminal_progress:
                    if active_cycle_request_id is None:
                        continue
                    if (
                        terminal_request_id is not None
                        and terminal_request_id != active_cycle_request_id
                    ):
                        continue
                    terminal = candidate_terminal

            if terminal is not None and active_cycle_request_id is not None:
                await push_evolution_status(
                    push_context,
                    team_evolution_end_update(active_cycle_request_id, terminal),
                    build_server_push_message,
                )
                closed_request_ids.add(active_cycle_request_id)
                active_cycle_request_id = None
    except Exception as exc:
        logger.warning("[TeamHelpers] evolution monitor failed: %s", exc)
        try:
            if active_cycle_request_id is None:
                return
            await push_evolution_status(
                push_context,
                build_evolution_status_update(
                    request_id=active_cycle_request_id,
                    status="end",
                    stage=TEAM_EVOLUTION_HIDDEN_STAGE,
                    message=f"团队技能演进分析失败: {exc}",
                ),
                build_server_push_message,
            )
        except Exception as push_exc:
            logger.warning("[TeamHelpers] push status notification failed: %s", push_exc)
