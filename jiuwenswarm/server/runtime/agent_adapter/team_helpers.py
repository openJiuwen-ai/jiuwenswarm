# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team agent streaming helpers."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.paths import (
    get_agent_teams_home,
    independent_member_workspace,
    team_home,
)
from openjiuwen.agent_teams.runtime import RunActionKind
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.agent_teams.schema.status import MEMBER_TRANSITIONS, MemberStatus
from openjiuwen.agent_teams.monitor import TeamStreamLogger
from openjiuwen.core.runner import Runner
from openjiuwen.core.common.logging import server_logger
from openjiuwen.harness import DeepAgent

from jiuwenswarm.agents.harness.team.team_manager import (
    TEAM_EVENT_QUEUE_MAXSIZE,
    TeamManager,
    get_team_manager,
)
from jiuwenswarm.common.log_preview import DEFAULT_PREVIEW_MAX_CHARS, preview_text
from jiuwenswarm.common.error_text import chat_error_payload, exception_text, non_empty_text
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
from jiuwenswarm.server.runtime.session.session_history import (
    append_compact_history_records,
    append_history_record,
)
from jiuwenswarm.common.invocation_context import (
    TRACE_CONTEXT_METADATA_KEY,
    TRACE_HEADER_EXPORTER_METADATA_KEY,
    get_current_invocation_context,
    trace_context_to_dict,
)
from jiuwenswarm.server.invocation_context_builder import build_invocation_context
from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import TeamMonitorHandler
from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk, is_retry_notice_payload
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog import (
    MEMBER_IN_FLIGHT_STATUSES,
    schedule_team_stall_watchdog,
)
from jiuwenswarm.server.runtime.agent_adapter.round_terminal_arbiter import (
    Outcome,
    ProposalSource,
    RoundTerminalArbiter,
)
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


def _new_team_event_queue() -> asyncio.Queue:
    return asyncio.Queue(maxsize=TEAM_EVENT_QUEUE_MAXSIZE)


def _safe_team_path_segment(value: str, fallback: str = "_") -> str:
    """Sanitize a value into one path segment for team workspace paths."""
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    normalized = normalized.strip("._-")
    return normalized[:96] or fallback


def _team_hide_teammate_enabled() -> bool:
    """Return whether non-leader teammate frames should be filtered out in team mode."""
    return os.environ.get(_HIDE_TEAMMATE_ENV_KEY, "").strip().lower() == "true"


def _is_retry_notice(parsed: dict[str, Any]) -> bool:
    """重试通知（rail 的"模型调用异常，将在 X 秒后进行第 N 次重试"）是过程不是结果：
    广播照发（前端扫光条需要），但不落盘——否则一次重试一条留痕，刷新后警告计数失真。
    判定口径在 stream_utils.is_retry_notice_payload（标记优先、文案兜底），
    与 interface.py 通用落盘器共用同一实现。"""
    return is_retry_notice_payload(parsed)


_INTERACT_REASON_ERROR_MAP: dict[str, str] = {
    "not_active": "Team is initializing, please try again later",
    "session_mismatch": "Session state mismatch, please refresh and retry",
    # 与 _FOLLOWUP_INTERACT_BOUNDARY_TIMEOUT_SEC（10s）对应：拆除中间态窗口的
    # 诚实时长提示（重试循环最长等 10s，超时后用户可安全重试）
    "gate_closed": "Team is shutting down, please try again later (in about 10 seconds)",
    "unknown_human_agent": "Member not found, please check the name",
    "human_agent_not_enabled": "Human agent is not yet available, please try again later",
    "no_team_backend": "Team backend not ready, please try again later",
    "agent_unavailable": "Target member not available, please check the member name",
    # pause 执行中拒绝受理：消息未投递，用户可安全重试
    "pause_in_progress": "Team is pausing, please retry in a moment",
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
    # pause_in_progress：消息未投递，重试窗内 pause 收尾则
    # first_request_ready → 转首请求 RESUME_FROM_PAUSE 恢复；超时回诚实错误。
    if normalized in {"agent_unavailable", "gate_closed", "not_active", "pause_in_progress"}:
        return True
    return normalized.startswith("deliver_to_leader_failed:")


@dataclass(slots=True)
class _FollowupInteractBoundaryResult:
    """Result of delivering a follow-up across a runtime boundary."""

    success: bool
    reason: str | None
    first_request_ready: bool


async def _interact_with_request_metadata(
        team_manager: Any,
        session_id: str,
        query: Any,
        request_metadata: dict[str, Any] | None,
) -> tuple[bool, str | None]:
    interact = team_manager.interact
    try:
        parameters = inspect.signature(interact).parameters.values()
        accepts_metadata = any(
            parameter.name == "request_metadata"
            or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    except (TypeError, ValueError):
        accepts_metadata = True
    if accepts_metadata:
        return await interact(
            session_id,
            query,
            request_metadata=request_metadata,
        )
    return await interact(session_id, query)


def build_team_request_metadata(request: Any) -> dict[str, Any]:
    """Build canonical Team metadata, including the current TraceContext."""
    if request is None:
        raise TypeError("request must be an AgentRequest")

    metadata = dict(getattr(request, "metadata", None) or {})
    metadata.pop("model_capabilities", None)
    metadata.pop(TRACE_CONTEXT_METADATA_KEY, None)
    metadata.pop(TRACE_HEADER_EXPORTER_METADATA_KEY, None)
    invocation = get_current_invocation_context()
    if invocation is None:
        try:
            invocation = build_invocation_context(request)
        except TypeError:
            invocation = None
    trace = invocation.trace if invocation is not None else None
    if trace is not None:
        metadata[TRACE_CONTEXT_METADATA_KEY] = trace_context_to_dict(trace)
    exporter_name = (
        invocation.metadata.get(TRACE_HEADER_EXPORTER_METADATA_KEY)
        if invocation is not None and isinstance(invocation.metadata, dict)
        else None
    )
    if isinstance(exporter_name, str) and exporter_name.strip():
        metadata[TRACE_HEADER_EXPORTER_METADATA_KEY] = exporter_name.strip()
    params = getattr(request, "params", None)
    if isinstance(params, dict):
        from jiuwenswarm.common.model_capabilities import normalize_model_input
        model_name = str(params.get("model_name") or "").strip()
        modes = normalize_model_input(params.get("model_input"))
        if model_name:
            metadata["model_capabilities"] = {
                "model_name": model_name,
                **({"model_input": list(modes)} if modes else {}),
            }
            bound = params.get("_resolved_model_input")
            if isinstance(bound, dict) and bound.get("model_name") == model_name:
                metadata["model_capabilities"]["model_endpoint"] = dict(bound.get("model_endpoint") or {})
        metadata.setdefault("mode", params.get("mode"))
        metadata.setdefault(
            "supports_user_interaction",
            params.get("supports_user_interaction") is not False,
        )
    return metadata


async def _deliver_followup_interact_across_boundary(
        team_manager: Any,
        session_id: str,
        query: Any,
        *,
        request_metadata: dict[str, Any] | None = None,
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
        success, reason = await _interact_with_request_metadata(
            team_manager,
            session_id,
            query,
            request_metadata,
        )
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


async def _deliver_followup_with_request_metadata(
        team_manager: Any,
        session_id: str,
        query: Any,
        *,
        request_metadata: dict[str, Any] | None,
        initial_reason: str | None,
) -> _FollowupInteractBoundaryResult:
    delivery = _deliver_followup_interact_across_boundary
    parameters = inspect.signature(delivery).parameters.values()
    accepts_metadata = any(
        parameter.name == "request_metadata"
        or parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )
    kwargs: dict[str, Any] = {"initial_reason": initial_reason}
    if accepts_metadata:
        kwargs["request_metadata"] = request_metadata
    return await delivery(team_manager, session_id, query, **kwargs)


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
                payload={
                    "event_type": "chat.error",
                    "error": "Team runtime is not active, please restart the task",
                },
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
) -> None:
    """Persist team identity when a team runtime becomes ready."""
    metadata = get_session_metadata(session_id)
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

    update_session_metadata(
        session_id=session_id,
        channel_id=_resolve_channel_id(channel_id),
        mode=mode,
        team_name=ready_team_name,
    )


def persist_workflow_runs(runs: dict[str, WorkflowRunState], session_id: str) -> None:
    """Persist WorkflowRunState dict to session metadata (file-based store)."""
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    runs_data = {run_id: run_state.model_dump() for run_id, run_state in runs.items()}
    metadata = _read_metadata(session_id, cache_bust=True)
    metadata[_WORKFLOW_RUNS_STATE_KEY] = runs_data
    _enqueue_write(session_id, metadata)


def restore_workflow_runs(session_id: str) -> dict[str, WorkflowRunState] | None:
    """Restore WorkflowRunState dict from session metadata."""
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata
    metadata = _read_metadata(session_id, cache_bust=True)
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


async def _fresh_start_if_round_terminal(
        team_manager: Any, session_id: str, query: Any
) -> bool:
    """回合已终态但长寿命流未收时，把本消息转为新流首请求。

    触发条件：流任务在 + 最近回合已广播终态（is_stream_round_terminal）。
    动作：stop 运行时（pool 移除；cold recover 重建）→ 清 initialized/waiter/
    终态标记 → 调用方按 first-request 起新流（新 request_id，帧归属/归组
    不再断链）。HITL 答案（InteractiveInput）不拦截：它必须走既有暂停恢复链。
    返回是否执行了 fresh-start 收流。

    为何 stop 而非 pause：fresh-start 的 resume 是同步紧随的，正中该窗口；cold
    recover（pool 移除后重建）是唯一实证可靠的下一轮重入路径。
    """
    from openjiuwen.core.session.interaction.interactive_input import InteractiveInput

    if isinstance(query, InteractiveInput):
        return False
    if not team_manager.has_stream_task(session_id):
        return False
    if not team_manager.is_stream_round_terminal(session_id):
        return False
    logger.info(
        "[TeamHelpers] stream alive but round terminal, starting fresh stream "
        "for new question: session_id=%s",
        session_id,
    )
    # 降级标记必须跨 fresh-start 存活（熔断开后本会话团队永远建不起来，
    # 追问轮仍按「完成+告警」收口）——cancel 的 finalize 会统一释放会话
    # 标记（_clear_terminal_session_markers），这里显式 capture/restore。
    degraded_detail = team_manager.session_degraded_detail(session_id)
    await team_manager.cancel_session_runtime(
        session_id, reason="round-terminal fresh start"
    )
    if degraded_detail is not None:
        team_manager.mark_session_degraded(session_id, degraded_detail)
    team_manager.clear_session_initialized(session_id)
    team_manager.clear_waiters(session_id)
    team_manager.clear_stream_round_terminal(session_id)
    return True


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


async def _runner_pool_has_running_team(session_id: str) -> bool:
    """探测 agent-core Runner 池：本会话是否有 RUNNING/PAUSING 状态的池条目。

    jiuwenswarm 本地注册（_active_team_names 等）在流末即清，与 agent-core
    池可能失同步——「零产出流 + 池中 RUNNING/PAUSING 条目」=
    REJECT_RUNNING 失同步实证。
    """
    try:
        from openjiuwen.agent_teams.runtime.pool import RuntimeState
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        from jiuwenswarm.agents.harness.team.team_manager import (
            _runner_team_runtime_manager,
        )

        manager = _runner_team_runtime_manager(GLOBAL_RUNNER)
        pausing = getattr(RuntimeState, "PAUSING", None)
        active_states = [RuntimeState.RUNNING]
        if pausing is not None:
            active_states.append(pausing)
        pool = getattr(manager, "pool", None)
        teams_for_session = (
            getattr(pool, "teams_for_session", None) if pool is not None else None
        )
        if not callable(teams_for_session):
            logger.warning(
                "[TeamHelpers] runner pool probe unavailable (no pool/teams_for_session): "
                "session_id=%s",
                session_id,
            )
            return False
        for entry in await teams_for_session(session_id):
            if getattr(entry, "state", None) in active_states:
                return True
        return False
    except Exception:
        logger.warning(
            "[TeamHelpers] runner pool probe failed: session_id=%s",
            session_id,
            exc_info=True,
        )
        return False


def _schedule_stale_running_entry_teardown(team_manager: TeamManager, session_id: str) -> None:
    """本流任务退出后拆除「池中 RUNNING 但本地注册已清」的失同步残留条目。

    挂当前流任务的 done_callback——任务退出（finally 清注册）即触发，
    零时序猜测；就地 terminate 会对当前任务自取消/自等死锁。
    拆除后下一问走冷重建（recover_team 唤醒，fresh-start 同款实证可靠路径）。
    """

    async def _teardown() -> None:
        try:
            # 复核此刻仍是那条失同步残留再拆：从调度（零产出分支）到本
            # 回调真正执行之间隔着本流 finally 的 settle 补发/强制终态/快照
            # 广播（锁库下实测数十秒），窗口内同一 session 可能已冷重建出
            # 健康运行时——误拆会让下一问零产出再撞一次 error，形成级联。
            if team_manager.has_stream_task(session_id):
                logger.info(
                    "[TeamHelpers] stale-entry teardown skipped (new stream active): "
                    "session_id=%s",
                    session_id,
                )
                return
            if (
                    team_manager.is_runtime_active(session_id)
                    or team_manager.is_runtime_pending(session_id)
            ):
                logger.info(
                    "[TeamHelpers] stale-entry teardown skipped (runtime re-registered): "
                    "session_id=%s",
                    session_id,
                )
                return
            if not await _runner_pool_has_running_team(session_id):
                logger.info(
                    "[TeamHelpers] stale-entry teardown skipped (pool entry gone/settled): "
                    "session_id=%s",
                    session_id,
                )
                return
            terminated = await team_manager.terminate_session_runtime(
                session_id, reason="reject_running zero-output recovery"
            )
            if not terminated:
                # 探池到 terminate 之间条目已落定/拆除（terminate 早退 False）——
                # 竞态良性，拆除目标已达成
                logger.info(
                    "[TeamHelpers] stale-entry teardown: entry settled concurrently: "
                    "session_id=%s",
                    session_id,
                )
                return
            if await _runner_pool_has_running_team(session_id):
                # terminate 报成功但池条目仍在（如 team_name 本地三源全空时
                # 停池步骤被跳过——现 terminate 已有池反查兜底，此处是最后
                # 观测哨）——拆除目标未达成，残留会让下一问再撞
                # REJECT_RUNNING；告警留痕，不自旋重试（下一问的零产出分支
                # 会再次调度本拆除）。
                logger.warning(
                    "[TeamHelpers] stale-entry teardown incomplete (pool entry still "
                    "running after terminate): session_id=%s",
                    session_id,
                )
        except Exception:
            logger.warning(
                "[TeamHelpers] stale-entry teardown failed: session_id=%s",
                session_id,
                exc_info=True,
            )

    def _on_stream_done(_task: asyncio.Task) -> None:
        asyncio.create_task(_teardown(), name=f"reject-recovery-{session_id}")

    current = asyncio.current_task()
    if current is not None:
        current.add_done_callback(_on_stream_done)
    else:
        # 非任务上下文（守卫正常在流任务内，不会到这里）——兜底直接起
        asyncio.create_task(_teardown(), name=f"reject-recovery-{session_id}")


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


async def ensure_monitor_handlers_for_active_runtime(
        channel_id: str | None,
        session_id: str,
        team_name: str,
        hide_dm: bool = False,
        enable_swarmflow: bool = False,
) -> None:
    """Attach TeamMonitorHandler and optionally WorkflowMonitorHandler for the active runtime.

    Both handlers obtain their own TeamMonitor from Runner (independent listeners on
    team_agent). WorkflowMonitorHandler is only created when enable_swarmflow is True.
    """
    tm = get_team_manager(channel_id)

    # --- TeamMonitorHandler ---
    existing_monitor = tm.get_monitor(session_id)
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
                    consumer_task = asyncio.create_task(
                        _consume_monitor_events(channel_id, session_id, monitor_handler)
                    )
                    monitor_handler.set_consumer_task(consumer_task)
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
    if existing_wf is not None:
        # Stopped handler still holds _runs in memory — prefer these
        initial_runs = existing_wf.get_run_states()
        # Merge disk-restored runs for any IDs not present in memory
        restored_from_disk = restore_workflow_runs(session_id)
        if restored_from_disk:
            for run_id, run_state in restored_from_disk.items():
                if run_id not in initial_runs:
                    initial_runs[run_id] = run_state
        # Clean up the stale handler reference
        tm.pop_workflow_handler(session_id)
    else:
        # No in-memory handler — restore from disk only
        initial_runs = restore_workflow_runs(session_id)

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
    )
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
            consumer_task = asyncio.create_task(
                _consume_workflow_events(channel_id, session_id, wf_handler),
                name=f"workflow_events_{_resolve_channel_id(channel_id)}_{session_id}",
            )
            wf_handler.set_consumer_task(consumer_task)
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
        evt_type = str(event.get("event_type") or "").strip()
        yield event
        if evt_type == "team.error":
            break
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
        await _broadcast_event(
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


async def _broadcast_event(
        channel_id: str | None, session_id: str, event: dict[str, Any]
) -> None:
    """Broadcast an event to all request queues waiting on the same session."""
    tm = get_team_manager(channel_id)
    if event and event.get("event_type") == 'team.error':
        event.update({"event_type": "chat.error"})
        # team.error 的 error 也可能是空串（异常类型丢失）：统一补非空兜底，
        # 否则前端只会看到一条无原文 warning 或把终态收成完成。
        event["error"] = non_empty_text(
            event.get("error"),
            event.get("error_message"),
            event.get("message"),
            fallback="team error (no error detail)",
        )
    result = tm.broadcast_event(session_id, event)
    if inspect.isawaitable(result):
        await result
    # 登记成员状态广播（流末快照补发帧的 old_status 数据源）——
    # 漏斗单点收口，覆盖 monitor 真实帧/快照帧/主流兜底帧/workflow 翻译帧。
    # spawned 帧携带初始状态，同样登记（否则首轮即快照的成员零记录）。
    member_evt = event.get("event") if isinstance(event, dict) else None
    if event.get("event_type") == "team.member" and isinstance(member_evt, dict):
        evt_type = member_evt.get("type")
        if evt_type == "team.member.status_changed":
            mid = str(member_evt.get("member_id") or "").strip()
            new_st = str(member_evt.get("new_status") or "").strip()
        elif evt_type == "team.member.spawned":
            mid = str(member_evt.get("member_id") or "").strip()
            new_st = str(member_evt.get("status") or "").strip()
        else:
            mid = new_st = ""
        if mid and new_st:
            tm.note_member_status_broadcast(session_id, mid, new_st)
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


def _is_legal_member_transition(old_status: str, new_status: str) -> bool:
    """old→new 是否为 MEMBER_TRANSITIONS 合法边（该表是 {from: [to, ...]}）。"""
    try:
        return MemberStatus(new_status) in MEMBER_TRANSITIONS.get(
            MemberStatus(old_status), ()
        )
    except ValueError:
        return False


async def _broadcast_team_state_snapshot(
        channel_id: str | None,
        session_id: str,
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

        # Broadcast member status snapshot
        # 快照帧补 old_status（语义=客户端上次所信状态，来自广播漏斗的
        # 跟踪表）。本函数是客户端拿到成员终态的最后保证通道，跳过即永失
        # （RPC 快照只在刷新/重连时兜底，在线客户端不自愈）——故只保留
        # 一条跳过规则「old==new 无迁移噪音」，其余降级发帧：
        # ① 零广播记录 / ③ old→new 非法压缩跳变（中间迁移帧死在流间空窗、
        #    或强制落库旁路迁移表）：仍发帧但**不带 old_status**——jiuwen-test
        #    M1 对非法边硬断言失败、空 old_status 仅软报告；且降级帧经
        #    _broadcast_event 漏斗登记 new_status，跟踪表同步收敛，下轮
        #    不再重复 WARNING。
        last_seen = team_manager.get_member_status_last_seen(session_id)
        skip_no_change = 0
        for m in snapshot.get("members", []):
            old_status = last_seen.get(m["member_id"])
            if old_status == m["status"]:
                skip_no_change += 1
                continue
            member_frame: dict[str, Any] = {
                "type": "team.member.status_changed",
                "team_id": team_id,
                "member_id": m["member_id"],
                "new_status": m["status"],
            }
            if old_status is None:
                logger.debug(
                    "[TeamHelpers] snapshot member frame without old_status "
                    "(no prior broadcast this session): session_id=%s "
                    "member_id=%s new=%s",
                    session_id,
                    m["member_id"],
                    m["status"],
                )
            elif _is_legal_member_transition(old_status, m["status"]):
                member_frame["old_status"] = old_status
            else:
                logger.warning(
                    "[TeamHelpers] snapshot member frame degraded (illegal "
                    "compressed transition, voided frames in inter-stream "
                    "gap; old_status omitted): session_id=%s member_id=%s "
                    "old=%s new=%s",
                    session_id,
                    m["member_id"],
                    old_status,
                    m["status"],
                )
            event = {
                "event_type": "team.member",
                "session_id": session_id,
                "event": member_frame,
            }
            _persist_team_history_event(channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)
        if skip_no_change:
            logger.debug(
                "[TeamHelpers] snapshot member frames skipped (no status "
                "change): session_id=%s count=%d",
                session_id,
                skip_no_change,
            )

        # Broadcast task status snapshot
        for t in snapshot.get("tasks", []):
            event = {
                "event_type": "team.task",
                "session_id": session_id,
                "event": {
                    "type": "team.task.status_snapshot",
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
                },
            }
            _persist_team_history_event(channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)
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


def _leader_task_completion_text(chunk: Any) -> str:
    """提取 leader 轮末 task_completion 的答案全文。

    leader 每个执行回合以 ``controller_output``/``task_completion`` 收尾（payload.data
    为 JsonDataFrame 列表，data.output 即该轮答案）；``parse_stream_chunk`` 对这类
    chunk 返回 None（静默丢弃）。纯文本/无工作流回合因此没有任何收尾信号
    （无 chat.final、team.completed 只在 workflow 完成时发），流空转到超时——
    本 helper 供消费循环补出 chat.final。
    """
    if getattr(chunk, "type", None) != "controller_output":
        return ""
    payload = getattr(chunk, "payload", None)
    inner_t = getattr(payload, "type", None) if payload is not None else None
    if inner_t is None and isinstance(payload, dict):
        inner_t = payload.get("type")
    inner_val = getattr(inner_t, "value", inner_t)
    if str(inner_val or "").strip().lower() != "task_completion":
        return ""
    data = getattr(payload, "data", None)
    if data is None and isinstance(payload, dict):
        data = payload.get("data", [])
    if not isinstance(data, (list, tuple)):
        return ""
    for item in data:
        item_data = getattr(item, "data", None)
        if isinstance(item_data, dict):
            output = item_data.get("output")
            if isinstance(output, str) and output.strip():
                return output
    return ""


def _enrich_teammate_event(parsed: dict[str, Any], chunk: Any) -> dict[str, Any]:
    """Enrich a parsed teammate event with role and source_member for frontend display."""
    parsed["role"] = TeamRole.TEAMMATE.value
    # TeamOutputSchema uses source_member (not member_name) for the member identifier
    source_member = getattr(chunk, "source_member", None)
    if source_member:
        parsed["member_name"] = str(source_member)
    return parsed


_TEAM_TOOL_RESULT_TEXT_LIMIT = 512


def _truncate_team_tool_result_event(parsed: dict[str, Any]) -> dict[str, Any]:
    """Trim large team tool result fields before forwarding them to clients."""
    if parsed.get("event_type") != "chat.tool_result":
        return parsed

    next_event = dict(parsed)
    truncated = False
    original_size = 0
    for key in ("result", "raw_output"):
        value = next_event.get(key)
        if not isinstance(value, str):
            continue
        original_size += len(value)
        if len(value) <= _TEAM_TOOL_RESULT_TEXT_LIMIT:
            continue
        next_event[key] = value[:_TEAM_TOOL_RESULT_TEXT_LIMIT]
        truncated = True

    if truncated:
        next_event["truncated"] = True
        next_event["original_size"] = original_size
    return next_event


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
    if not rail.signal_trigger and not rail.review_trigger:
        logger.info(
            "[TeamHelpers] evolution monitor skipped because team evolution is disabled: "
            "channel_id=%s session_id=%s source=%s",
            channel_id,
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


def _resolve_team_slash_skills_dir(session_id: str) -> str | None:
    metadata = get_session_metadata(session_id)
    team_name = str(metadata.get("team_name") or "").strip()
    if not team_name:
        return None
    return str(team_home(team_name) / "team-workspace" / "skills")


def _team_spec_skills_dir(team_spec: Any) -> str:
    workspace = getattr(team_spec, "workspace", None)
    root_path = str(getattr(workspace, "root_path", "") or "").strip()
    if root_path:
        return str(Path(root_path) / "skills")
    team_name = str(getattr(team_spec, "team_name", "") or "").strip()
    return str(team_home(team_name) / "team-workspace" / "skills")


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
        request_metadata: dict[str, Any] | None = None,
) -> asyncio.Queue:
    """Start a team stream round and register its waiter queue."""
    # Sync team observability with current config before streaming.
    # Runner.run_agent_team_streaming auto-attaches handlers when
    # is_initialized() is True; this call ensures init/shutdown
    # matches the latest config toggle.
    from jiuwenswarm.agents.harness.team.team_manager import sync_team_observability

    sync_team_observability()
    await team_manager.prepare_runtime_activation(session_id, team_name)
    # 每轮起跑前刷新在跑团队的计费 trace（RESUME_FROM_PAUSE 复用池中暂停运行时，
    # 其模型池 trace 头仍是首轮装配时的值）：不刷新则次轮起模型调用的
    # x-hag-trace-id 冻结在首轮，云端按 trace 归集后后续轮 FINISH consumedPoints=0。
    # 首轮/冷恢复时池中无条目，refresh 内部按缺项静默跳过。
    refresh_trace = getattr(team_manager, "refresh_active_team_trace_for_round", None)
    if callable(refresh_trace):
        await refresh_trace(session_id, team_name, request_metadata)
    request_queue = _new_team_event_queue()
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
    stream_task = asyncio.create_task(
        _consume_stream_with_query(
            channel_id,
            session_id,
            team_spec,
            query,
            round_id=round_id,
            request_id=request_id,
            envs=stream_envs or None,
        )
    )
    team_manager.register_stream_task(session_id, stream_task)
    return request_queue


async def process_team_message_stream(
        request: Any,
        inputs: dict[str, Any],
        deep_agent: DeepAgent,
) -> AsyncIterator[AgentResponseChunk]:
    """Process a team-mode streaming request."""
    session_id = request.session_id or "default"
    rid = request.request_id
    channel_id = request.channel_id

    team_manager = get_team_manager(channel_id)
    # 长寿命团队流内压缩事件按「当前用户轮」落盘：每个用户请求入口更新一次
    # 最近 request_id，避免沿用流启动时的旧 id。
    _set_current_request_id = getattr(team_manager, "set_current_request_id", None)
    if callable(_set_current_request_id):
        _set_current_request_id(session_id, rid)
    # 用户轮次号（HITL 挂起标记的 epoch 清除门判据）不在此处入口 bump：
    # 入口 bump 发生在任何投递尝试之前，投递失败（not_active/runner_failed）
    # 也会推高 epoch，同轮晚到的 final/delta 随即误清挂起标记。所有用户侧
    # 投递通道（本函数 follow-up 经 _interact_with_request_metadata、
    # swarmflow 人类成员回复直调）统一漏斗到 TeamManager.interact，epoch
    # 在投递被 Runner 运行时确认接受后于 interact 内推进。首问/冷重建
    # 新流不涉及挂起标记（流局部变量随旧流消亡），无需推进。
    language = _resolve_request_language(request)
    query = _normalize_team_query(
        inputs.get("query", ""),
        channel_id=channel_id,
        language=language,
    )
    query_text = query if isinstance(query, str) else ""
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
    # 例外见 _fresh_start_if_round_terminal：回合已终态但长寿命流未收时，
    # 本消息按新流首请求处理（收旧流、清标记），不落入 follow-up 旧流断链。
    # pause 执行中到达的请求：等 pause 收尾后再分类。否则旧
    # stream/waiter 尚在会被误判 follow-up，受理后 pause 拆旧资源致事件流
    # 所有权归零、永久失联。不持生命周期锁等待（pause 自身持锁，持锁等=死锁）；
    # 等待结束后自然落到下方既有分类代码重读标记，不缓存等待前的判断。
    if team_manager.is_pause_in_progress(session_id):
        logger.info(
            "[TeamHelpers] pause in progress, deferring request classification: "
            "session_id=%s",
            session_id,
        )
        if not await team_manager.wait_pause_finished(session_id):
            logger.warning(
                "[TeamHelpers] pause wait timed out, rejecting request: session_id=%s",
                session_id,
            )
            # 终帧即错误帧（is_complete=True 的 chat.error）：gateway_normalize 把
            # is_complete 且 event_type=chat.error 的 chunk 转换为 failed 终帧。
            # 非终态错误帧 + payload=None 空终帧会被转成 succeeded，前端把这条
            # 从未投递的被拒消息记成"已完成"（与下方 TeamAgent create 失败分支
            # 的既有口径一致）。
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": _INTERACT_REASON_ERROR_MAP["pause_in_progress"],
                },
                is_complete=True,
            )
            return
    await _fresh_start_if_round_terminal(team_manager, session_id, query)

    has_active_waiters = team_manager.has_waiters(session_id)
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
        request_metadata = build_team_request_metadata(request)
        resolved_mode = str(request_metadata.get("mode") or "").strip()
        # Page-selected model name (from chat page model selector). Used as a
        # fallback for team members whose ``modes.team.agents.*.model`` is not
        # explicitly configured, so cluster mode honors the page model when no
        # per-agent model is set in config.yaml.
        params_obj = getattr(request, "params", None)
        requested_model_name = (
                                   str(params_obj.get("model_name") or "").strip()
                                   if isinstance(params_obj, dict)
                                   else ""
                               ) or None
        # Provider-based assembly: build members from the shared config source,
        # no pre-built parent DeepAgent required.
        team_spec = await team_manager.get_swarm_enriched_team_spec(
            session_id=session_id,
            mode=resolved_mode,
            project_dir=request_metadata.get("project_dir"),
            request_id=rid,
            channel_id=channel_id,
            request_metadata=request_metadata,
            requested_model_name=requested_model_name,
        )
        _persist_team_file_monitor_roots(session_id, team_spec)
    except Exception as exc:
        logger.exception("[TeamHelpers] TeamAgent create failed: %s", exc)
        # 终帧即错误帧（is_complete=True 的 chat.error）：gateway_normalize 把
        # is_complete 且 event_type=chat.error 的 chunk 转换为 failed 终帧。
        # 原先错误帧非终态、随后补 payload=None 的空终帧 → e2a.complete succeeded，
        # 前端把建立失败的回合记成"已完成"
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload=chat_error_payload(
                exc,
                fallback="team agent create failed",
            ),
            is_complete=True,
        )
        return

    team_name = team_spec.team_name
    team_skills_dir = _team_spec_skills_dir(team_spec)
    ensure_ready = getattr(team_manager, "ensure_team_shared_skills_ready_for_session", None)
    shared_skills_ready_prepared = False
    if is_first_request and callable(ensure_ready):
        try:
            ensure_ready(session_id, team_spec)
            shared_skills_ready_prepared = True
        except Exception:
            # 技能共享目录链接是增强能力不是前置条件：链接失败（如 EDR 拦截
            # cmd.exe 导致 junction 创建被拒 WinError 5）不影响整个团队流。
            logger.exception(
                "[TeamHelpers] team shared skill links init failed; continuing without them: session_id=%s",
                session_id,
            )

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
                {"event_type": "chat.error", "error": content, **slash_meta}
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

    try:
        first_request_source = "first"
        if not is_first_request:
            logger.info(
                "[TeamHelpers] follow-up team request: channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            # V2: follow-up 不创建 waiter —— 一个 session 只保留一个 waiter（原始 stream 的）。
            # follow-up 的唯一目的是 interact() 把 query 发给 team，
            # 后续的 team events 由原始 waiter 的 while 循环产出，
            # 通过 Gateway 的 fan_out 路由机制分发到各 channel。
            # 之前 follow-up 也创建 waiter 导致 _broadcast_event 广播到两个 queue，
            # 同一事件被 yield 两次 → Gateway dispatch 两次 → 重复消息。
            if query:
                success, reason = await _interact_with_request_metadata(
                    team_manager,
                    session_id,
                    query,
                    request_metadata,
                )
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
                        boundary_result = await _deliver_followup_with_request_metadata(
                            team_manager,
                            session_id,
                            query,
                            request_metadata=request_metadata,
                            initial_reason=reason,
                        )
                        success = boundary_result.success
                        reason = boundary_result.reason
                        first_request_ready = boundary_result.first_request_ready
                        # 「运行时残留 + gate 已关」自愈：拆除卡死/中断留下的残留条目
                        # （pool entry 与流标记还在、interact_gate 已关）会让 follow-up
                        # 永远撞 gate_closed、永不自愈（用户只能重启进程）——主动拆除
                        # 残留运行时，让本请求落入冷重建（recover_team 唤醒）而非报错。
                        if (
                                not success
                                and not first_request_ready
                                and (reason or "") == "gate_closed"
                                and await _team_session_has_runtime(team_manager, session_id)
                        ):
                            logger.warning(
                                "[TeamHelpers] stale runtime with closed gate detected, "
                                "terminating for cold rebuild: channel_id=%s session_id=%s",
                                _resolve_channel_id(channel_id),
                                session_id,
                            )
                            try:
                                await team_manager.terminate_session_runtime(
                                    session_id, reason="gate_closed stale-entry recovery"
                                )
                            except Exception:
                                logger.warning(
                                    "[TeamHelpers] stale-entry terminate failed: session_id=%s",
                                    session_id,
                                    exc_info=True,
                                )
                            first_request_ready = not await _team_session_has_runtime(
                                team_manager, session_id
                            )
                    if not success and first_request_ready:
                        preparation = await _prepare_first_team_request(
                            team_manager=team_manager,
                            session_id=session_id,
                            channel_id=channel_id,
                            request_id=rid,
                            query=query,
                        )
                        if preparation.error_chunks is not None:
                            for chunk in preparation.error_chunks:
                                yield chunk
                            return
                        is_first_request = not preparation.recovered_runtime
                        if is_first_request:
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
                        final_reason = reason or ""
                        # gate_closed 曾在此静默结束流（视为 shutdown race）——但消息实际
                        # 未投递到任何成员（上方投递重试已耗尽），静默 = 用户消息被吞：
                        # 前端收到空终帧当成功空回合，整轮卡片（含身份行/头像）消失。
                        # 与其他失败原因同规：先广播错误再收尾，前端留痕。
                        error_msg = _INTERACT_REASON_ERROR_MAP.get(
                            final_reason,
                            "Failed to send message, please try again later",
                        )
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload={
                                "event_type": "chat.error",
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

            if not is_first_request:
                if _is_cron_request_id(rid):
                    request_queue = _new_team_event_queue()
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
                    "[TeamHelpers] follow-up request submitted without waiter: "
                    "channel_id=%s session_id=%s request_id=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    rid,
                )
                # NOTE: do NOT emit is_processing=False here.
                # A follow-up request only enqueues the query into the running
                # team stream; the actual LLM work still happens inside
                # _consume_stream_with_query. The real "round complete" signal
                # will be broadcast by that background stream once team.completed
                # arrives, and forwarded to the frontend via the long-lived
                # waiter that was registered by the first request.
                # The deferred placeholder below tells the Gateway not to
                # auto-emit is_processing=False when this short stream ends,
                # which prevents the frontend from flashing
                # "finished -> wait -> running again" before the LLM replies.
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=channel_id,
                    payload={
                        "event_type": "chat.processing_status_deferred",
                        "session_id": session_id,
                    },
                    is_complete=False,
                )
                # 不再自发 is_complete 终帧：外层 facade（interface.py 消费循环结尾）
                # 对每条流统一补唯一终止帧。此前此处再发一帧 is_complete=True，导致
                # 一条 follow-up 流出现两个终止帧——桌面端 deferred 守卫一次性消费后，
                # 第二个终止帧穿透兜底被误判为回合完成（2026-10-08 专家团 HITL 续跑
                # 事故：计费 FINISH 随答案提交提前收口、上报链 final 断链，续跑产出
                # 的计费与交付全部丢失）。
                return

        if is_first_request:
            if callable(ensure_ready) and not shared_skills_ready_prepared:
                try:
                    ensure_ready(session_id, team_spec)
                    shared_skills_ready_prepared = True
                except Exception:
                    # 技能链接初始化失败不阻塞团队流，降级为不带共享技能继续。
                    logger.exception(
                        "[TeamHelpers] team shared skill links init failed; continuing without them: session_id=%s",
                        session_id,
                    )
            # 模式切换上下文交接：装团后首个团队回合，
            # 把切换前的前情块拼进 query（消费即清标记，失败不阻塞起跑）
            from jiuwenswarm.server.runtime.agent_adapter.context_handoff import (
                maybe_wrap_query_with_handoff,
            )

            query = maybe_wrap_query_with_handoff(
                session_id=session_id,
                request_id=rid,
                query=query,
            )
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
                request_metadata=request_metadata,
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
                        if isinstance(event, dict) and event.get("event_type") == "team.error":
                            break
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
                        if isinstance(event, dict):
                            if event.get("event_type") == "team.error":
                                break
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
                payload=chat_error_payload(
                    exc,
                    fallback="team event stream failed",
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
        team_manager.reset_seen_team_events(session_id)
        team_manager.reset_workflow_completed(session_id)
        logger.info(
            "[TeamHelpers] stream ended, cleared round markers: "
            "channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id), session_id,
        )
    finally:
        if request_queue is not None:
            team_manager.remove_waiter(session_id, rid)
            if _is_cron_request_id(rid):
                team_manager.pop_cron_completion(session_id)
            if not team_manager.has_waiters(session_id):
                logger.info(
                    "[TeamHelpers] cleared waiter set: session_id=%s",
                    session_id,
                )


# leader 模型错误后判定回合死亡的静默窗口：窗口内主流零产出（chunk 计数不涨）
# 且期间无回合收尾信号，才认定本轮死亡。需大于模型重试回退周期（agent-core
# StreamController 的重试间隔为数秒级），30s 覆盖典型回退且不至于让用户等太久。
_LEADER_ROUND_DEATH_PROBE_SEC = 30.0
# settle 补判终态的静默确认窗（秒）：settle 是瞬时快照，leader 发言当口任务板
# 恰空会被误判"回合落定"——终态延迟一个窗口发出，窗口内有新内容帧即作废。
_SETTLE_TERMINAL_QUIET_SEC = 2.0
# settle 读数未就绪（None）的续窗上限：耗尽后强制发终态，
# 不再是旧语义的"放弃等 team.completed"。读数不可得可能是 DB 读池饱和/
# 30s 看门狗级抖动，3 窗（≈6s）会把瞬时不可用升级成不可逆失败帧；
# 取 30 窗 ×2s ≈ 60s，覆盖看门狗量级后再兜底。
_SETTLE_TERMINAL_MAX_ATTEMPTS = 30
# settle False（确未落定）的两层重评预算：final 当口的 False 多为
# leader 收尾迁移落库前的毫秒级时序差或成员排空
# 途中，裸赌 team.completed 会把「边沿未触发/门槛泄漏/零任务门禁」的接续轮
# 永久挂死。① 事件驱动：后续 team.member/team.task/workflow.updated 帧到达
# 即重评（settle 判据本来就是状态真值——状态变了就该重评，不等定时器）；
# ② 定时器兜底：事件链静默死亡时按本预算续窗。
# 持续 False = 确有在途工作，耗尽后退回等 team.completed 旧行为（不会更糟）
# ——不强制收口，防误杀成员长模型调用中的合法静默。
_SETTLE_FALSE_RECHECK_SEC = 15.0
_SETTLE_FALSE_MAX_ATTEMPTS = 8
# 事件驱动重评的去抖间隔：团队落定过程状态帧密集到达，DB 点查不必每帧一次
_SETTLE_RECHECK_DEBOUNCE_SEC = 0.5

# 主理人死亡但成员仍在工作时不补终态：成员回报会经 mailbox 唤醒主理人续跑，
# 收尾由恢复后的正常路径负责，探针按窗口续探。上限兜底成员永忙（卡死）
# 导致轮次永不收尾——超时后仍补终态解锁前端输入。
_LEADER_ROUND_DEATH_PROBE_MAX_EXTENSIONS = 20
# 续探判定"成员仍在工作"的执行中状态（MemberStatus.busy 之外的旁证）
_MEMBER_IN_FLIGHT_EXEC_STATUSES = frozenset({"starting", "running", "completing"})


async def _count_in_flight_members(channel_id: str | None, session_id: str) -> int:
    """统计仍有在途工作的成员数（在途口径与停摆看门狗一致：status ∈
    {busy, starting, restarting}——拉起/重启途中也算在途——或执行状态进行中）。

    快照不可用按 0 处理——退化方向是维持旧行为（补终态），不会更糟。
    （get_team_snapshot 的 members 已剔除 leader，见 team_monitor_handler。）
    """
    try:
        tm = get_team_manager(channel_id)
        monitor_handler = tm.get_monitor_handler(session_id)
        if monitor_handler is None:
            return 0
        snapshot = await monitor_handler.get_team_snapshot()
        if not snapshot:
            return 0
        count = 0
        for m in snapshot.get("members", []):
            if (
                    m.get("status") in MEMBER_IN_FLIGHT_STATUSES
                    or m.get("execution_status") in _MEMBER_IN_FLIGHT_EXEC_STATUSES
            ):
                count += 1
        return count
    except Exception:
        logger.debug(
            "[TeamHelpers] count in-flight members failed: session_id=%s",
            session_id,
            exc_info=True,
        )
        return 0


def _schedule_leader_round_death_probe(
        channel_id: str | None,
        session_id: str,
        round_id: Any,
        *,
        error_text: str,
        liveness: Any,
        completion_signals: Any,
        previous: asyncio.Task | None,
        propose: Any,
) -> asyncio.Task:
    """（重新）调度 leader 轮死亡探针，返回新任务供调用方持有/取消。

    团队模式下 chat.error 是非终态警告（流继续），但 leader 重试耗尽转 IDLE 时
    回合实际死亡且无任何终态帧——探针在这个窗口向裁决器提交判死提案
    （去重/发帧/级联收流由裁决器收口，探针只管检测）。
    三个保险：流已终结则不补（正常收尾路径负责）；窗口内有产出则不补（已恢复）；
    窗口内已有回合收尾信号则不补（防误杀已完成回合）。
    第四个判定：探针醒来时仍有成员在途工作（busy/执行中）则不补——成员回报
    会经 mailbox 唤醒主理人续跑，此时补失败终态会让前端解锁输入、把用户追问
    steer 进仍在运行的团队（语义错位），且唤醒轮内容会被前端锁进已死 run
    （error 终态不被迟到 delta 点亮）。改为广播一条等待警告（chat.error 在前端
    映射为非终态横幅）并按窗口续探，直到成员全部落定或达到续探上限。

    liveness / completion_signals: 零参数可调用，分别返回主流已消费 chunk 数与
    已广播的回合收尾信号数（每次错误以最新值为基线）。
    propose: 裁决器提案入口（RoundTerminalArbiter.propose）——判死提案携带
    error 文本；终态发射、错误史复位（防长寿命流后续轮次误带陈旧错误）、
    级联收流均由裁决器单点完成。
    """
    if previous is not None and not previous.done():
        previous.cancel()

    async def _probe() -> None:
        baseline_chunks = liveness()
        baseline_signals = completion_signals()
        extensions = 0
        waiting_warned = False
        while True:
            try:
                await asyncio.sleep(_LEADER_ROUND_DEATH_PROBE_SEC)
            except asyncio.CancelledError:
                return
            try:
                tm = get_team_manager(channel_id)
                if not tm.has_stream_task(session_id):
                    return
                if liveness() != baseline_chunks or completion_signals() != baseline_signals:
                    return
                # 仍有成员在途工作：回合不算死，广播等待警告（仅首次）并续探
                in_flight = await _count_in_flight_members(channel_id, session_id)
                if in_flight > 0 and extensions < _LEADER_ROUND_DEATH_PROBE_MAX_EXTENSIONS:
                    extensions += 1
                    if not waiting_warned:
                        waiting_warned = True
                        await _broadcast_event(
                            channel_id,
                            session_id,
                            {
                                "event_type": "chat.error",
                                "session_id": session_id,
                                "rid": round_id,
                                "error": (
                                    "主理人模型调用中断，团队仍在运行"
                                    f"（{in_flight} 名成员工作中），成员回报后将自动继续"
                                ),
                            },
                        )
                    logger.info(
                        "[TeamHelpers] leader round dead but members in flight, "
                        "probe extended: channel_id=%s session_id=%s round_id=%s "
                        "in_flight=%s extension=%s/%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        round_id,
                        in_flight,
                        extensions,
                        _LEADER_ROUND_DEATH_PROBE_MAX_EXTENSIONS,
                    )
                    continue
                logger.warning(
                    "[TeamHelpers] leader round presumed dead after model error: "
                    "channel_id=%s session_id=%s round_id=%s idle=%.0fs",
                    _resolve_channel_id(channel_id),
                    session_id,
                    round_id,
                    _LEADER_ROUND_DEATH_PROBE_SEC,
                )
                # 判死提案：终态发帧/打标/错误史复位/级联收流（追问按新首
                # 请求走 RESUME_FROM_PAUSE，帧带新 request_id，前端归属链
                # 不断）全部在裁决器单点完成
                outcome = await propose(
                    {
                        "source": ProposalSource.DEATH_PROBE,
                        "error": (
                                error_text.strip()
                                or "Leader round did not recover after model error"
                        ),
                    }
                )
                # 提案被否决 ≠ 已收口：去重命中（终态帧已发出、信号已递增）
                # 才可退出；若只是另一终态源瞬时占位后广播失败回滚
                # （completion_signals 仍为 0），退出即零收口——继续守
                # 下一探测窗口重试（与看门狗同口径）。
                if outcome != Outcome.SUPPRESSED or completion_signals() > 0:
                    return
                continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug(
                    "[TeamHelpers] leader round death probe failed: session_id=%s",
                    session_id,
                    exc_info=True,
                )
                return

    return asyncio.create_task(_probe(), name=f"leader-death-probe-{session_id}")


# 判死兜底**总时长**（从成员耗尽帧到达起算，不是接管提示后的追加时长）：
# t=0 成员耗尽 → agent-core 摘牌+回池+通报，并武装 300s 接管提示
# → t=300 注入接管提示 → t=600 本兜底判死提案（即提示后再留 300s 观察窗）。
# 取值不变式：总时长 600s ≤ 客户端 600s 自救预算。
_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC = 600.0
_member_exhaustion_timers: dict[str, asyncio.Task] = {}


def _member_exhaustion_timer_key(
        session_id: str,
        round_id: Any,
        member_name: str | None,
) -> str:
    """兜底定时器键：带回合号，避免跨回合复用流时互相误伤。

    ``round_id`` 为空（旧调用/测试）时退回不带回合的旧键，兼容既有用例。
    """
    if round_id is None:
        return f"{session_id}:{member_name or '?'}"
    return f"{session_id}:{round_id}:{member_name or '?'}"


def _arm_member_exhaustion_fallback(
        channel_id: str | None,
        session_id: str,
        member_name: str | None,
        *,
        propose: Any,
        round_id: Any = None,
) -> None:
    """武装成员耗尽兜底：仍有无主 PENDING 任务 → 裁决器判死提案。

    读取口径 = 「PENDING 且无 assignee」的**回池任务**数
    （``team_unassigned_pending_count_db``），不是全团队非终态任务数——
    否则其他成员合法的长任务会被误判成"无人接棒"而误杀回合。
    回合收尾时由 ``_cancel_member_exhaustion_fallbacks`` 主动撤表；
    迟到的提案仍会被裁决器去重闸 SUPPRESSED。

    定时器键带 ``round_id``：流跨回合复用时，下一回合的兜底不得被上一回合
    的收尾/撤表误伤，上一回合的迟到 fire 也不得读到下一回合的回池任务。
    """
    key = _member_exhaustion_timer_key(session_id, round_id, member_name)
    previous = _member_exhaustion_timers.pop(key, None)
    if previous is not None and not previous.done():
        previous.cancel()

    async def _watch() -> None:
        try:
            await asyncio.sleep(_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC)
            from jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog import (
                team_unassigned_pending_count_db,
            )

            unassigned = await team_unassigned_pending_count_db(
                channel_id, session_id,
            )
            # None = 读数不可得：按"不收口"保守处理（信息缺失不判死）。
            if unassigned is not None and unassigned > 0:
                logger.warning(
                    "[TeamHelpers] member exhaustion fallback fires: "
                    "session_id=%s member=%s unassigned_pending=%d",
                    session_id,
                    member_name,
                    unassigned,
                )
                await propose({
                    "source": ProposalSource.MEMBER_EXHAUSTED,
                    "error": (
                        f"成员 {member_name or '?'} 耗尽后任务无人接棒"
                    ),
                })
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "[TeamHelpers] member exhaustion fallback failed: "
                "session_id=%s",
                session_id,
                exc_info=True,
            )

    task = asyncio.create_task(
        _watch(), name=f"member-exhausted-kill-fallback-{session_id}",
    )
    task.add_done_callback(
        lambda _t: _member_exhaustion_timers.pop(key, None)
    )
    _member_exhaustion_timers[key] = task
    logger.info(
        "[TeamHelpers] member exhaustion kill-fallback armed: "
        "session=%s round=%s member=%s delay=%ds",
        session_id,
        round_id,
        member_name,
        int(_MEMBER_EXHAUSTED_KILL_FALLBACK_SEC),
    )


def _cancel_member_exhaustion_fallbacks(
        session_id: str,
        round_id: Any = None,
) -> None:
    """回合收尾撤掉该会话（指定回合）的成员耗尽兜底定时器。

    兜底是"回合内成员耗尽后无人接棒"的安全网；回合已终态/流已结束，
    任何迟到 fire 都只会在下一回合制造误判，必须主动取消。

    ``round_id`` 非空时只撤该回合的定时器：流跨回合复用时，旧流的收尾
    不得连带撤掉新流刚武装的兜底。
    """
    if round_id is None:
        prefix = f"{session_id}:"
    else:
        prefix = f"{session_id}:{round_id}:"
    for key in [k for k in _member_exhaustion_timers if k.startswith(prefix)]:
        task = _member_exhaustion_timers.pop(key, None)
        if task is not None and not task.done():
            task.cancel()


def _cancel_member_exhaustion_fallbacks_if_terminal(
        outcome: Any,
        session_id: str,
        round_id: Any = None,
) -> None:
    """裁决器已发终态（emitted_*）时撤掉本回合的成员耗尽兜底。

    settle 提案可能被推迟/否决（deferred/suppressed），此时保留兜底；
    只有真正发出终态帧才撤，避免把安全网提前拆掉。
    """
    if isinstance(outcome, str) and outcome.startswith("emitted"):
        _cancel_member_exhaustion_fallbacks(session_id, round_id)


async def _handle_budget_stop_frame(
        *,
        parsed: dict[str, Any],
        is_leader: bool,
        chunk: Any,
        channel_id: str | None,
        session_id: str,
        arbiter: Any,
        round_id: Any = None,
) -> bool:
    """Handle a budget-tagged final frame.

    agent-core 的收尾序列（停成员/回池/总结轮）已在域内完成：
    - leader：只提案干净终态（ITERATION_EXHAUSTED），并即时收流；
    - 成员：记账 + 武装判死兜底（回池任务 600s 内无人接棒才判死）。

    Returns:
        True = 回合应在该帧后立即收流（leader 预算耗尽）。
    """
    budget_stop = parsed.get("stop_reason")
    if budget_stop not in ("max_rounds", "budget_total"):
        return False
    if is_leader:
        # leader 触顶帧 = 收尾序列已进入终态边界。成员判死兜底
        # 必须立即撤表——收尾轮会把在途任务回池，600s 后兜底会把
        # “收尾自己造成的无主 PENDING”误读成无人接棒。
        _cancel_member_exhaustion_fallbacks(session_id, round_id)
        await arbiter.propose({
            "source": ProposalSource.ITERATION_EXHAUSTED,
            "scope": (
                "total" if budget_stop == "budget_total" else "leader"
            ),
        })
        return True
    logger.warning(
        "[TeamBudget] iteration-exhausted frame detected: member=%s "
        "session=%s stop_reason=%s",
        getattr(chunk, "source_member", None),
        session_id,
        budget_stop,
    )
    _arm_member_exhaustion_fallback(
        channel_id,
        session_id,
        getattr(chunk, "source_member", None),
        propose=arbiter.propose,
        round_id=round_id,
    )
    return False


_TERMINAL_CASCADE_PAUSE_TIMEOUT_SEC = 15.0
_TERMINAL_CASCADE_STOP_TIMEOUT_SEC = 10.0


async def _team_round_settled(channel_id: str | None, session_id: str) -> bool | None:
    """零任务问答轮的收尾补判（三态）。

    team.completed 的门禁要求「有任务且全终态」（agent-core is_team_completed
    条件①），消息制委派/纯问答团从不建任务行 → 回合无任何终态帧、长寿命流
    永挂、前端永久「正在思考」。chat.final 到达时按 settle 三件套补判：
    零在途成员 + 零非终态任务 + 零未读消息。

    返回：True=落定可收尾；False=确未落定（成员在途/有非终态任务/有未读，
    等 team.completed 的旧行为）；None=读数不可得（monitor 快照未就绪、DB
    读取失败）——调用方应延迟重试而非放弃。

    例外：`TeamNotEstablishedError`（团队从未建立——team_info
    无行 / 会话动态表不存在）原样上抛。这是确定性终结而非"读数瞬态失败"，
    续窗重试永不收口，调用方应立即带 error 终态判死。
    """
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    try:
        from jiuwenswarm.server.runtime.agent_adapter.team_stall_watchdog import (
            team_leader_in_flight,
            team_progress_snapshot,
            team_progress_snapshot_db,
        )

        progress = await team_progress_snapshot(channel_id, session_id)
        if progress is None:
            # live 快照不可得（monitor 未挂上/事件链静默死亡）→ DB 对照兜底，
            # 与停摆看门狗的 live+DB 双读数同构；DB 也不可得才算未知
            progress = await team_progress_snapshot_db(channel_id, session_id)
        if progress is None:
            # False/None 也落明细（哪个子条件拒的）——此前只在 True 时
            # 落日志，False 现场无法区分零任务门禁/门槛泄漏/时序窗误拒
            logger.info(
                "[TeamHelpers] settle check unknown: progress snapshot "
                "unavailable (live+db) -> None, session_id=%s",
                session_id,
            )
            return None
        # 第四元（成员数）是停摆看门狗新增的读数，settle 不用；兼容旧 3 元。
        in_flight, pending, _recent, *_ = progress
        if in_flight > 0 or pending > 0:
            logger.info(
                "[TeamHelpers] settle check not settled: in_flight=%d pending=%d "
                "-> False, session_id=%s",
                in_flight,
                pending,
                session_id,
            )
            return False
        # leader 在途。两份快照都刻意剔除 leader
        # （成员面板语义），settle 看不见 leader 的排空轮/追问轮——终态会
        # 抢跑（已完成→跳变正在思考）。leader 行 execution_status 经
        # execution_changed 事件写穿 DB、随回合翻转。
        leader_busy = await team_leader_in_flight(channel_id, session_id)
        if leader_busy is None:
            logger.info(
                "[TeamHelpers] settle check unknown: leader in-flight reading "
                "unavailable -> None, session_id=%s",
                session_id,
            )
            return None
        if leader_busy:
            logger.info(
                "[TeamHelpers] settle check not settled: leader_in_flight=True "
                "-> False, session_id=%s",
                session_id,
            )
            return False
        unread = await _team_has_unread_messages(channel_id, session_id)
        if unread is None:
            logger.info(
                "[TeamHelpers] settle check unknown: unread reading unavailable "
                "-> None, session_id=%s",
                session_id,
            )
            return None
        if unread:
            logger.info(
                "[TeamHelpers] settle check not settled: unread=True -> False, "
                "session_id=%s",
                session_id,
            )
            return False
        logger.info(
            "[TeamHelpers] settle check settled: in_flight=%d pending=%d "
            "leader_in_flight=%s unread=%s -> True, session_id=%s",
            in_flight,
            pending,
            leader_busy,
            unread,
            session_id,
        )
        return True
    except TeamNotEstablishedError:
        raise
    except Exception:
        logger.info(
            "[TeamHelpers] team round settle check failed (treated as unknown): "
            "session_id=%s",
            session_id,
            exc_info=True,
        )
        return None


async def _team_has_unread_messages(channel_id: str | None, session_id: str) -> bool | None:
    """team.db 是否有“会阻塞回合收口”的未读（与 is_team_completed 条件③同口径）。

    使用 DAO 的 ``has_blocking_unread_messages``：无运行时成员
    （``UNSTARTED`` / ``STOPPED`` / ``SHUTDOWN``）的未读不计入——它们没有
    消费者，等它们读消息会把回合永远钉住（取消广播发给未启动成员）。
    直信收件人行缺失同样无消费者，也不计入；PAUSED / ERROR /
    SHUTDOWN_REQUESTED 仍保持阻塞，避免吞掉真实业务未读。

    若运行环境中的 openjiuwen 较旧、DAO 没有新方法，则回退到严格
    ``has_unread_messages`` 并打 WARNING。

    访问链与 team_stall_watchdog.team_progress_snapshot_db 一致；解析不到
    team_name / DB 不可用返回 None（调用方按「未落定」退化）。

    例外：`TeamNotEstablishedError`（团队从未建立=确定性终结）
    原样上抛——注意必须在外层 `except Exception`，否则内层
    raise 经 finally 后仍会被外层吞回 None。
    """
    from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import (
        TeamNotEstablishedError,
    )

    try:
        from openjiuwen.agent_teams.context import reset_session_id, set_session_id
        from openjiuwen.agent_teams.spawn.shared_resources import get_shared_db
        from openjiuwen.agent_teams.tools.database.config import DatabaseConfig

        from jiuwenswarm.agents.harness.team.config_loader import (
            resolve_team_sqlite_db_path,
        )
        from jiuwenswarm.common.config import get_config
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        tm = get_team_manager(channel_id)
        team_name = str(tm.get_active_team_name(session_id) or "").strip()
        if not team_name:
            team_name = str(
                (get_session_metadata(session_id) or {}).get("team_name") or ""
            ).strip()
        if not team_name:
            return None
        db_path = resolve_team_sqlite_db_path(get_config())
        if db_path is None:
            return None
        db = get_shared_db(
            DatabaseConfig(db_type="sqlite", connection_string=str(db_path))
        )
        token = set_session_id(session_id)
        try:
            await db.initialize()
            # 读路径不前置建表 DDL（与 get_team_snapshot_from_db 同规）：
            # 前置写锁 DDL 会挤占进程唯一写锁；表不存在 = 团队从未建立，
            # 由下方 TeamNotEstablishedError 分支确定性收口。
            message_dao = db.message
            if message_dao is None:
                return None
            unread_check = getattr(
                message_dao, "has_blocking_unread_messages", None
            )
            if not callable(unread_check):
                unread_check = getattr(message_dao, "has_unread_messages", None)
                if not callable(unread_check):
                    logger.warning(
                        "[TeamHelpers] team unread-messages check unavailable: "
                        "session_id=%s openjiuwen DAO has neither "
                        "has_blocking_unread_messages nor has_unread_messages",
                        session_id,
                    )
                    return None
                logger.warning(
                    "[TeamHelpers] openjiuwen DAO lacks "
                    "has_blocking_unread_messages; falling back to strict "
                    "has_unread_messages: session_id=%s",
                    session_id,
                )
            try:
                return await unread_check(team_name)
            except Exception as read_err:
                # 会话动态表不存在 = 团队从未建立（确定性终结），
                # 上抛让 settle 复核立即收口；瞬态错误仍归 None。
                if "no such table" in str(read_err):
                    raise TeamNotEstablishedError(
                        f"session dynamic tables missing for session '{session_id}' "
                        f"(team never built): {read_err}"
                    ) from read_err
                return None
        finally:
            reset_session_id(token)
    except TeamNotEstablishedError:
        # 确定性终结（团队从未建立）：穿透给 settle 复核立即收口，
        # 不得被下方通用 except 吞回 None。
        raise
    except Exception as exe:
        logger.warning(
            "[TeamHelpers] team unread-messages check failed: session_id=%s, %s",
            session_id,
            exe,
            exc_info=True,
        )
        return None


def _cascade_park_runtime_after_terminal(
        channel_id: str | None,
        session_id: str,
        round_id: Any,
        *,
        source: str,
) -> asyncio.Task:
    """判死补终态后的级联收流，fire-and-forget。

    探针/看门狗补终态只解锁前端；若首请求流与运行时继续活着，追问会被判
    follow-up，真产出走旧流（帧带旧 request_id）——前端新 run 归属断链，
    表现为先「本轮无响应」再永久「正在思考」。级联把运行时 park 成 PAUSED：
    kernel close_stream → runner 流自然结束 → 流任务退出（has_stream_task
    变 False）→ 追问按新首请求走 RESUME_FROM_PAUSE，帧带新 request_id，
    归属链恢复；运行时现场保留可续跑（不丢在途成员状态）。

    pause 挂死（agent-core A3：harness ack 无超时）时降级 stop（pool 移除，
    追问走 COLD_RECOVER）。必须独立任务逃生：探针/看门狗会被流收尾的
    finally 取消，在自身任务内 await 级联会被自我取消打断。
    """

    async def _cascade() -> None:
        try:
            tm = get_team_manager(channel_id)
            if not tm.has_stream_task(session_id):
                return
            try:
                await asyncio.wait_for(
                    tm.pause_session_runtime(
                        session_id, reason=f"{source} terminal-cascade"
                    ),
                    timeout=_TERMINAL_CASCADE_PAUSE_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "[TeamHelpers] terminal cascade pause timed out, fallback to "
                    "stop: channel_id=%s session_id=%s round_id=%s source=%s",
                    _resolve_channel_id(channel_id),
                    session_id,
                    round_id,
                    source,
                )
                try:
                    await asyncio.wait_for(
                        tm.cancel_session_runtime(
                            session_id, reason=f"{source} pause-timeout-fallback"
                        ),
                        timeout=_TERMINAL_CASCADE_STOP_TIMEOUT_SEC,
                    )
                except Exception:
                    logger.warning(
                        "[TeamHelpers] terminal cascade stop fallback failed: "
                        "session_id=%s",
                        session_id,
                        exc_info=True,
                    )
            if tm.has_stream_task(session_id):
                # pause/stop 的清理路径都应已收流；仍活着说明清理异常，兜底
                # 直杀——否则追问永远走 follow-up 旧流。
                leftover = tm.pop_stream_task(session_id)
                if leftover is not None and not leftover.done():
                    leftover.cancel()
                logger.warning(
                    "[TeamHelpers] terminal cascade force-closed leftover stream "
                    "task: session_id=%s source=%s",
                    session_id,
                    source,
                )
            logger.info(
                "[TeamHelpers] terminal cascade done: channel_id=%s session_id=%s "
                "round_id=%s source=%s",
                _resolve_channel_id(channel_id),
                session_id,
                round_id,
                source,
            )
        except Exception:
            logger.warning(
                "[TeamHelpers] terminal cascade failed: session_id=%s source=%s",
                session_id,
                source,
                exc_info=True,
            )

    return asyncio.create_task(_cascade(), name=f"team-terminal-cascade-{session_id}")


async def _consume_stream_with_query(
        channel_id: str | None,
        session_id: str,
        team_spec: Any,
        initial_query: str,
        *,
        round_id: int,
        request_id: str | None = None,
        envs: dict[str, Any] | None = None,
) -> None:
    """Consume the team stream in the background and broadcast parsed events."""
    _envs = envs or {}
    hide_dm: bool = bool(_envs.get("hide_dm", False))
    received_chunks = 0
    # 探针活性计数只数 leader 帧：成员帧（含成员的死讯 chat.error）
    # 与 leader 错误同流到达会污染 received_chunks 基线，导致"leader 耗尽 + 成员
    # 接连死亡"时探针误判"窗口内有活动"自我放弃，回合零终态帧、前端误标已完成。
    # leader 的任何帧（delta/final/tool_call/reasoning 等）都算活性，长工具静默
    # 不误杀（工具执行期本就无帧，与原语义一致）。
    leader_activity_chunks = 0
    first_model_output_at: float | None = None
    emitted_ask_user_request_ids: set[str] = set()
    # 本轮 leader 累计正文（合成 chat.final 的兜底内容；leader final 落定即重置，
    # 防跨轮污染——流是跨用户轮次长寿命的，不重置会把前轮文本带进下一轮气泡）
    leader_round_text = ""
    # leader 发言/思考的泡序号（多气泡分卡边界：同一用户轮内 leader 多次发言各成一卡；
    # reasoning chunk 带当轮 seq，前端按 seq 把思考归到对应发言卡）
    leader_bubble_seq = 0
    # 当前「发言 → task_completion」周期内是否已广播过 leader chat.final：
    # leader 的答案会以 answer chunk（原生 final）与 controller_output/task_completion
    # （同文全文）两种形态各到一次——合成兜底前查此标记，已发过就跳过，
    # 否则同文双发（多气泡时间线下两个 final 各开一卡 → 重复展示、历史双写）；
    # 每次 task_completion 判定后复位，不影响后续无原生 final 的纯文本回合
    leader_final_emitted = False
    # 本周期经 task_completion 合成的 chat.final 文本：部分模型（GLM 实证）的
    # answer 原生帧晚于 task_completion 到达（顺序与上面守卫假设相反），
    # chat.final 分支据此文丢弃同文迟到重复帧——否则同文双发开两卡、历史同 id 双写
    leader_synth_text = ""
    # 纯文本回合的即时收尾标记：仅当本轮无任何团队活动（无团队事件/无工具调用/
    # 无成员产出）且 leader 以 task_completion 收尾时置位——下一轮循环开头 break
    # （运行时暂停，下次发送 resume_from_pause 热恢复）。leader 先答、成员后报的
    # 回合不断流（成员确认实测晚于主理人总结到达）。
    finish_after_final = False
    saw_tool_call = False
    saw_teammate_output = False
    # 每帧循环开头重置；提前声明供 _is_clean_text_round 闭包引用
    final_from_completion = False
    # leader 模型错误后的回合死亡探针任务（chat.error 非终态化的配套：
    # leader 重试耗尽转 IDLE 时回合实际死亡但无任何终态帧——探针在错误后
    # 零产出的情况下补发 processing_status 终态，防前端 run 永远 running）
    death_probe_task: asyncio.Task | None = None
    # 停摆看门狗：死亡探针只管"leader 错误后零产出"；停摆是另一族——
    # leader 正常收尾但任务已下发、零成员在途（重试断片未派发/成员未启动），
    # 回合无人推进且 team.completed 永不成立。回合开始广播后启动，随流回收
    stall_watchdog_task: asyncio.Task | None = None
    # 挂起标记置位时的用户轮次号快照（epoch 门输入，裁决器只存布尔——
    # 清除点只允许「作答后」（当前轮次号已推进）的恢复产出清标记——同一暂停轮
    # ask 之后晚到的带正文 final（leader 先输出正文再调提问工具时，原生/合成
    # final 可能晚于 ask 到达）若误清，流末强制兜底会给挂起待作答的回合补
    # 带 error 的终态帧。
    pending_interaction_turn = -1
    # 降级轮标记已上移到 TeamManager（会话级，tm_.has_session_degraded）——
    # 熔断开后团队在本会话永远建不起来，且追问轮走 fresh-start 起新流实例，
    # 流内局部标记会随旧实例销毁。
    # 消费方：settle 撞 TeamNotEstablishedError 时——见过降级告警 = 主理人已
    # 单干交付，按「完成+告警」干净收口；没见过则带 error 判死+级联收流。

    # Reset the team-events flag at the start of a new round so chat.final
    # can correctly determine whether the team is active.
    tm_ = get_team_manager(channel_id)
    tm_.reset_seen_team_events(session_id)
    tm_.reset_workflow_completed(session_id)
    lg: TeamStreamLogger | None = None
    stream_cancelled = False

    def _pause_in_progress() -> bool:
        _check = getattr(tm_, "is_pause_in_progress", None)
        return bool(_check(session_id)) if callable(_check) else False

    # 回合终态裁决器：七条收尾路径的判定与发帧单点——
    # 去重/豁免/形态/时机/级联全在裁决器内，本循环只提交提案与喂账本
    # （note_*）。终态相关轮级状态（completion_signals/错误史/产出标记/
    # 团队活动/建团尝试/挂起交互/重评标记/静默窗与补评任务）全部收编进裁决器账本。
    arbiter = RoundTerminalArbiter(
        session_id=session_id,
        round_id=round_id,
        broadcast=lambda payload: _broadcast_event(channel_id, session_id, payload),
        settled_check=lambda: _team_round_settled(channel_id, session_id),
        has_stream_task=lambda: tm_.has_stream_task(session_id),
        is_pause_in_progress=_pause_in_progress,
        mark_round_terminal=lambda: tm_.mark_stream_round_terminal(session_id),
        clear_round_terminal=lambda: tm_.clear_stream_round_terminal(session_id),
        cascade=lambda source: _cascade_park_runtime_after_terminal(
            channel_id, session_id, round_id, source=source
        ),
        has_session_degraded=lambda: tm_.has_session_degraded(session_id),
        session_degraded_detail=lambda: tm_.session_degraded_detail(session_id),
        settle_quiet_sec=_SETTLE_TERMINAL_QUIET_SEC,
        settle_none_max_attempts=_SETTLE_TERMINAL_MAX_ATTEMPTS,
        settle_false_recheck_sec=_SETTLE_FALSE_RECHECK_SEC,
        settle_false_max_attempts=_SETTLE_FALSE_MAX_ATTEMPTS,
        settle_recheck_debounce_sec=_SETTLE_RECHECK_DEBOUNCE_SEC,
    )

    def _is_clean_text_round() -> bool:
        """本地可证的干净纯文本轮：本轮无团队事件、无工具调用、无成员产出，
        且收尾信号来自 task_completion（leader 任务真实完成）。
        should_finish_round 判定与 finish_after_final 即时收尾判定共用。"""
        return (
                final_from_completion
                and not tm_.has_seen_team_events(session_id)
                and not saw_tool_call
                and not saw_teammate_output
        )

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
        await _broadcast_event(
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
        stall_watchdog_task = schedule_team_stall_watchdog(
            channel_id,
            session_id,
            round_id,
            # 活性口径用全量流帧（received_chunks，含成员/团队事件）——停摆语义是
            # "无人干事"，与死亡探针的"leader 是否活着"（只数 leader 帧）不同
            liveness=lambda: received_chunks,
            completion_signals=lambda: arbiter.completion_signals,
            # 判死终态改提案裁决器（去重/发帧/级联收流单点）
            propose=arbiter.propose,
        )
        stream_trace_enabled = bool(
            _envs.get(_STREAM_TRACE_ENV_KEY) or os.environ.get(_STREAM_TRACE_ENV_KEY)
        )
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
        async for chunk in Runner.run_agent_team_streaming(
                agent_team=team_spec,
                inputs={"query": initial_query},
                session=session_id,
                envs=envs,
                stream_logger=lg,
        ):
            # 纯文本/已完成工作流回合即时收尾：上轮 chat.final 已发 + 回合完成
            # 信号已广播，剩余 trailing chunk（usage 等）不再需要
            if finish_after_final:
                break
            received_chunks += 1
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
            is_leader = _is_leader_output(chunk)
            is_teammate = _is_teammate_output(chunk)
            if not is_leader and not is_teammate:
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
            if _team_hide_teammate_enabled() and not is_leader:
                continue
            # agent-core 自愈重试的提示帧（llm_output + payload.retrying）：
            # 不进文本业务流（防 "[Retry N/10]" 文本污染合成 final 与成员子聊天框），
            # 但也不整条丢弃——改广播为独立的 chat.retry_status 事件（带结构化
            # attempt/max_attempts），前端回合头显示轻量重试状态（
            # 重试风暴期间前端零交代，用户只见"正在生成"）。
            _raw_payload = getattr(chunk, "payload", None)
            if (
                    getattr(chunk, "type", None) == "llm_output"
                    and isinstance(_raw_payload, dict)
                    and _raw_payload.get("retrying")
            ):
                # 成员归因：teammate chunk 带 source_member（同 _enrich_teammate_event
                # 口径），前端据此把重试状态路由到成员行（成员重试不再挤占主对话
                # 重试行——那行只显示 leader 自己的重试）
                _source_member = getattr(chunk, "source_member", None)
                await _broadcast_event(
                    channel_id,
                    session_id,
                    {
                        "event_type": "chat.retry_status",
                        "session_id": session_id,
                        "rid": round_id,
                        "attempt": _raw_payload.get("attempt"),
                        "max_attempts": _raw_payload.get("max_attempts"),
                        "error": str(_raw_payload.get("content") or "").strip(),
                        **(
                            {"member_name": str(_source_member)}
                            if _source_member
                            else {}
                        ),
                    },
                )
                continue
            parsed = parse_stream_chunk(chunk)
            # leader 轮末 task_completion（携带该轮答案全文）被 parse 丢弃，
            # 纯文本/无工作流回合因此没有 chat.final、没有回合完成信号，流空转到
            # 超时，前后端回合边界错位（后续消息被 follow-up 并入 旧流，两问答案揉进一个气泡）。
            # 这里把它合成 chat.final（本轮 leader
            # 累计正文快照），走下方统一的 chat.final 分支（广播 + 收尾判定）。
            final_from_completion = False
            if parsed is None and is_leader:
                completion_text = _leader_task_completion_text(chunk)
                if completion_text:
                    if leader_final_emitted:
                        # 本周期已广播过原生 chat.final：task_completion 携带的是
                        # 同一段答案全文，再合成即同文双发——跳过并复位周期标记
                        leader_final_emitted = False
                    else:
                        parsed = {
                            "event_type": "chat.final",
                            # 本轮全文优先（task_completion 携带）；delta 累积 buffer 仅兜底
                            "content": completion_text or leader_round_text,
                            "role": TeamRole.LEADER.value,
                        }
                        final_from_completion = True
                        # 记录合成文本：迟到的同文原生 final 在下方 chat.final 分支丢弃
                        leader_synth_text = str(parsed["content"] or "")
                        # 合成即重置：buffer 已完成本轮使命
                        leader_round_text = ""
            if parsed is not None:
                # 新一轮内容到达 = 旧流上已有新回合在跑（团队自发续跑/迟到回报
                # 唤醒）——清除回合终态标记，让下一条用户消息回归 follow-up 判定。
                # 只认内容帧（delta/final/reasoning/tool_call）：终态帧与 usage 等
                # 收尾尾随帧不清除（它们紧跟着 terminal 到达，会误清刚打的标记）。
                _parsed_event_type = parsed.get("event_type")
                if _parsed_event_type in ("chat.delta", "chat.reasoning", "chat.tool_call"):
                    # 内容帧：计数 + 终态标记清除（认所有内容帧）+ 再武装
                    # （只认 leader——成员迟到产出复位会让流末兜底给已干净
                    # 终态的回合再补带 error 帧）全部收编在裁决器
                    arbiter.note_content_frame(is_leader=is_leader)
                # HITL 答案到达后的恢复产出 = 挂起已解除——清除本轮挂起
                # 标记（它是轮级语义：本轮暂停待恢复；流级粘性会把一次
                # HITL 拦死同流后续所有轮的 settle 补终态）。
                # 限定 leader 帧：标记语义是「leader 等用户输入」，只有
                # leader 产出能证明恢复——成员并行输出/晚到帧不算。
                # 轮次号门：只有「作答后」（epoch 已推进）的产出才算恢复
                # 证据；同一暂停轮 ask 之后晚到的帧不得清。
                # chat.final 也算恢复产出：恢复轮可能全程只产 final（纯文本
                # 回合的 task_completion 合成 final 没有 delta 前导）——清除
                # 面若不含 final，挂起标记会留成永久拦死。这与上方回合终态
                # 标记的窄清除面不冲突：final 清 HITL 标记安全（轮次号门挡住
                # 同轮晚到 final），但清回合终态标记不安全，故两者分列。
                if (
                        _parsed_event_type
                        in ("chat.delta", "chat.reasoning", "chat.tool_call", "chat.final")
                        and is_leader
                        and tm_.user_turn_epoch(session_id) != pending_interaction_turn
                ):
                    arbiter.clear_pending_interaction()
                # 本轮团队活动置位（dissolved 判定的本轮 scope 判据；复位在
                # 终态发射点统一做——零产出新回合没有内容帧，不能靠帧到达复位）。
                # 判据只认 team.member/team.task/workflow.updated（成员/任务真实
                # 存在=建团成功）——不含 team.runtime_ready：它在 activation 时
                # 即发、先于 build_team，建团失败轮也有，证明不了"团队建成"
                # （含它则 dissolved 恒成立、判死分支死亡）
                if parsed.get("event_type") in _TEAM_BUILDING_EVENT_TYPES:
                    arbiter.note_team_activity()
                    # 团队真建成（有成员/任务活动）→ 降级语义在本会话终结：
                    # 清除会话级降级标记，避免残留详情被后续轮次误用
                    tm_.clear_session_degraded(session_id)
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
                if not is_leader and parsed.get("event_type") == "chat.reasoning":
                    continue
                if _is_duplicate_ask_user_question(parsed, emitted_ask_user_request_ids):
                    continue
                # Skip non-leader __interaction__ (permission ASK) — approval
                # is routed internally via the leader; only leader
                # interactions are forwarded to the frontend.
                if not is_leader and parsed.get("event_type") == "chat.ask_user_question":
                    continue
                if parsed.get("event_type") == "chat.ask_user_question":
                    # leader 向用户发问 = 回合挂起等输入（HITL），
                    # 流末零终态兜底不得补终态（暂停待恢复，不是终结）
                    pending_interaction_turn = tm_.user_turn_epoch(session_id)
                    arbiter.set_pending_interaction(pending_interaction_turn)
                    logger.info(
                        "[TeamHelpers] pending interaction flagged: "
                        "channel_id=%s session_id=%s round_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        round_id,
                    )
                parsed["rid"] = round_id
                if is_teammate:
                    saw_teammate_output = True
                    parsed = _enrich_teammate_event(parsed, chunk)
                    # 成员文本输出归因落盘（member_name + content），
                    # 供刷新后前端重放成员子聊天框
                    _persist_member_final_output(channel_id, session_id, parsed)
                    # 成员工具事件归因落盘（成员视图工具活动跨刷新恢复）
                    _persist_member_tool_event(channel_id, session_id, parsed)
                elif is_leader:
                    # 探针活性计数：leader 任何帧都算活性
                    leader_activity_chunks += 1
                    # 标记 role=leader，使 _build_logical_targets() 走 godview 兜底
                    # （leader 不在 _ROLE_FANOUT 中，落到 [godview]）。
                    parsed["role"] = TeamRole.LEADER.value
                    # 累计本轮 leader 正文（task_completion 合成 chat.final 的兜底内容）
                    if parsed.get("event_type") == "chat.delta":
                        leader_round_text += str(parsed.get("content") or "")
                    # leader 产出实质正文 = 此前的模型错误已恢复，
                    # 清除未恢复错误史（注意 chat.error 后补的空 chat.final 无正文，
                    # 不会误清）；同时置位本轮内容判据（降级/解散干净收口的
                    # 零产出校验用——leader_round_text 在 final 落定即重置，
                    # 收口时点拿不到，须在此留痕）；并解除 HITL 挂起标记——
                    # leader 产出了实质正文 = 已恢复在跑（覆盖「恢复轮只产
                    # final 不产 delta」形态）。挂起标记的清除带用户轮次号门：
                    # 同一暂停轮 ask 之后晚到的带正文 final 不是恢复证据，不得清。
                    if (
                            parsed.get("event_type") in ("chat.delta", "chat.final")
                            and str(parsed.get("content") or "").strip()
                    ):
                        arbiter.note_leader_output(str(parsed.get("content") or ""))
                        if tm_.user_turn_epoch(session_id) != pending_interaction_turn:
                            arbiter.clear_pending_interaction()
                    # 多气泡：leader 的 reasoning 打当轮泡序号——
                    # 思考先于发言到达，前端按 seq 把思考归到"紧接着的发言卡"
                    if parsed.get("event_type") == "chat.reasoning":
                        parsed["bubble_seq"] = leader_bubble_seq
                if parsed.get("event_type") == "chat.tool_call":
                    saw_tool_call = True
                    _tc = parsed.get("tool_call") or {}
                    if not isinstance(_tc, dict):
                        _tc = {}
                    # 工具名两层取（对齐 _persist_member_tool_event 口径）：
                    # 顶层 tool_name 优先，其次 tool_call.name/tool_name——
                    # 漏判会让真·建团失败轮被当纯单干轮记「已完成」
                    _tool_name = str(
                        parsed.get("tool_name")
                        or _tc.get("name") or _tc.get("tool_name") or ""
                    )
                    if _tool_name == "build_team":
                        arbiter.note_build_attempt()
                parsed = _truncate_team_tool_result_event(parsed)
                if parsed.get("event_type") == "team.runtime_ready":
                    ready_team_name = str(parsed.get("team_name") or team_spec.team_name)
                    activation_kind = str(parsed.get("activation_kind") or "").strip()
                    sync_team_identity_metadata(
                        channel_id=channel_id,
                        session_id=session_id,
                        mode="team",
                        ready_team_name=ready_team_name,
                        activation_kind=activation_kind,
                    )
                    tm = get_team_manager(channel_id)
                    # 注意：不能在此 clear_session_degraded——runtime_ready 在
                    # activation 时即发（先于 build_team，建团失败轮也有；resume
                    # 轮也有），在此清除会把追问轮的降级标记抹掉、settle 撞未建立
                    # 误判死。清除点=团队事件置位处（团队
                    # 真建成才有团队事件）。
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
                        hide_dm=hide_dm,
                        enable_swarmflow=bool(getattr(team_spec, "enable_swarmflow", False)),
                    )
                    # 人类成员：注册 team→user 通知回调（消息抵达人类席位 →
                    # team.human_prompt 帧，前端成员视图显示待回答问题）
                    await _register_human_inbound_hooks(
                        channel_id, session_id, ready_team_name
                    )
                    ensure_team_evolution_watcher(
                        channel_id,
                        session_id,
                        source="runtime_ready",
                    )
                elif parsed.get("event_type") == "team.member":
                    # 成员 spawn（含运行时 /join 进来的人类席位）：刷新人类入站回调注册
                    inner_member_event = parsed.get("event")
                    if (
                            isinstance(inner_member_event, dict)
                            and inner_member_event.get("type") == "team.member.spawned"
                    ):
                        await _register_human_inbound_hooks(
                            channel_id, session_id, team_spec.team_name
                        )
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
                    await _broadcast_event(
                        channel_id,
                        session_id,
                        {
                            "event_type": "chat.error",
                            "error": error_msg,
                            "reason": reason,
                            "session_id": session_id,
                            "rid": round_id,
                        },
                    )
                    # 投递失败已广播 chat.error，收尾帧必须带 error——
                    # 由裁决器发（去重/打标/账本复位单点）
                    outcome = await arbiter.propose(
                        {"source": ProposalSource.INTERACT_FAILED, "error": error_msg}
                    )
                    _cancel_member_exhaustion_fallbacks_if_terminal(
                        outcome, session_id, round_id,
                    )
                    continue
                elif parsed.get("event_type") == "team.completed":
                    # Team completed this round——SDK 三条件即真值，
                    # 统计键恒在（值可 None）；错误史携带、去重、
                    # 打标、账本复位由裁决器收口
                    outcome = await arbiter.propose(
                        {
                            "source": ProposalSource.TEAM_COMPLETED,
                            "member_count": parsed.get("member_count"),
                            "task_count": parsed.get("task_count"),
                        }
                    )
                    # 回合已发终态：本回合的成员耗尽兜底不得跨到下一回合误杀。
                    _cancel_member_exhaustion_fallbacks_if_terminal(
                        outcome, session_id, round_id,
                    )
                    # 回合终态发出后复位流级轮次标记，
                    # 让后续纯文本追问轮仍有 finish_after_final 即时收尾资格
                    saw_tool_call = False
                    saw_teammate_output = False
                    continue
                elif parsed.get("event_type") == "chat.error":
                    await _broadcast_event(channel_id, session_id, parsed)
                    # 降级轮标记（会话级，存 TeamManager——跨 fresh-start 新流
                    # 实例存活）：build_team 熔断转降级的告警帧到达——后续 settle
                    # 撞"团队从未建立"时按「完成+告警」收口而非判死；详情文本
                    # 一并留存，供「零产出降级轮」收口时作 error 文案
                    if parsed.get("degraded"):
                        tm_.mark_session_degraded(
                            session_id, str(parsed.get("error") or "")
                        )
                    # 团队轮内故障落盘。chat.error 在团队模式是非终态警告
                    # （此前只广播不落盘，重启后"本轮曾出错"留痕蒸发）；extra.warning
                    # 供前端与终态错误（整轮判失败）区分；成员错误附 member_name 归因。
                    # 重试通知（"模型调用异常…第 N 次重试"）是过程不是结果：广播照发
                    # （前端扫光条），但不落盘——否则一次重试一条留痕，警告聚合计数失真。
                    # 结构化标记优先（retry_notice=True），文案匹配仅兜底旧框架
                    if not _is_retry_notice(parsed):
                        append_history_record(
                            session_id=session_id,
                            request_id=f"{round_id}-error-{int(time.time() * 1000)}",
                            channel_id=_resolve_channel_id(channel_id),
                            role="assistant",
                            event_type="chat.error",
                            content=str(parsed.get("error") or ""),
                            timestamp=time.time(),
                            extra={
                                "warning": True,
                                **(
                                    {"member_name": str(parsed.get("member_name"))}
                                    if parsed.get("member_name")
                                    else {}
                                ),
                            },
                            mode="team",
                        )
                    if not is_leader and not _is_retry_notice(parsed) and not parsed.get("degraded"):
                        # 成员模型重试穷尽（终结性 [181001] 透传）
                        # → 判死兜底（agent-core 已摘牌+回池+通报）
                        if "[181001]" in str(parsed.get("error") or ""):
                            _arm_member_exhaustion_fallback(
                                channel_id,
                                session_id,
                                parsed.get("member_name"),
                                propose=arbiter.propose,
                            )
                    if is_leader and not _is_retry_notice(parsed) and not parsed.get("degraded"):
                        # 注意：重试通知不进本分支——通知是 rail 过程性广播（马上自动重试），
                        # 不是"未恢复错误史"：挂探针会在重试回退窗口（0.5-2s 后还有一次
                        # 模型调用静默期）误补失败终态；round_unrecovered_error 同理，
                        # 通知后恢复产出的清除逻辑（chat.delta/final）才是它的语义边界。
                        # degraded 标记（build_team 熔断降级等会话级降级告警）也不进
                        # 本分支——此时主理人已被引导单干，轮次预期正常完成：错误史会让
                        # PS 终帧带 error 把"完成+告警"误记成整轮失败，探针补的带 error
                        # 终态同理。广播与 warning 落盘在上方已照常完成。
                        # 记录本轮未恢复的 leader 模型错误史，
                        # 供 team.completed 等收尾帧携带（根治"重试耗尽却记已完成"）
                        arbiter.note_leader_error(
                            non_empty_text(
                                parsed.get("error"),
                                fallback="Leader model call failed (no error detail)",
                            )
                        )
                        await _broadcast_event(
                            channel_id,
                            session_id,
                            {
                                "event_type": "chat.final",
                                "content": "",
                                "session_id": session_id,
                                "rid": round_id,
                            },
                        )
                        # chat.error 在团队模式是非终态警告（前端只挂横幅不收尾），
                        # 但 leader 重试耗尽转 IDLE 时回合实际死亡且再无终态帧——
                        # 挂死亡探针：窗口内零产出且无收尾信号则提案裁决器判死
                        death_probe_task = _schedule_leader_round_death_probe(
                            channel_id,
                            session_id,
                            round_id,
                            error_text=str(parsed.get("error") or ""),
                            liveness=lambda: leader_activity_chunks,
                            completion_signals=lambda: arbiter.completion_signals,
                            previous=death_probe_task,
                            propose=arbiter.propose,
                        )
                    continue
                # chat.final 的终态判定改用状态真值而非事件历史：
                # seen_team_events 依赖 monitor 事件链存活，链静默死亡时恒 False
                # 会把长流协作中每个 leader 发言都误收口（主对话动不动「已完成」。
                # 即发只保留「本地可证的干净纯文本轮」（无团队事件/工具/成员产出
                # 且收尾来自 task_completion）；其余一律 settle 三件套 + 静默窗。
                if parsed.get("event_type") == "chat.final":
                    tm_ = get_team_manager(channel_id)
                    should_finish_round = (
                            tm_.is_workflow_completed(session_id) or _is_clean_text_round()
                    )
                    # 多气泡：leader 每次发言各打一卡序号——
                    # 客户端同 seq 覆盖（重试去重）、新 seq 封段开新卡；
                    # 随载荷进历史落盘 extra，刷新后按段恢复
                    if is_leader:
                        # 迟到的原生 final 与本周期合成帧同文（answer chunk 晚于
                        # task_completion 到达）→ 丢弃：不广播、不占泡序号、不落盘，
                        # 防同文双发开两卡 + 历史同 id 双写。比对后即消费合成文本，
                        # 避免误伤后续周期同文的新发言；不同文（真重新生成）正常放行。
                        if (
                                not final_from_completion
                                and leader_synth_text
                                and str(parsed.get("content") or "") == leader_synth_text
                        ):
                            leader_synth_text = ""
                            # 打标帧与合成帧同文被去重时，stop_reason 仍必须
                            # 被消费——否则预算耗尽会被"同文双发去重"吞掉，
                            # 裁决器收不到 ITERATION_EXHAUSTED 提案。
                            if await _handle_budget_stop_frame(
                                    parsed=parsed,
                                    is_leader=is_leader,
                                    chunk=chunk,
                                    channel_id=channel_id,
                                    session_id=session_id,
                                    arbiter=arbiter,
                                    round_id=round_id,
                            ):
                                finish_after_final = True
                            continue
                        # 标记本周期已发 final（含合成），轮末 task_completion
                        # 据此跳过重复合成
                        leader_final_emitted = True
                        if not final_from_completion:
                            # 原生 final 落定：旧合成文本失效（防跨周期误伤同文新发言）
                            leader_synth_text = ""
                        parsed["bubble_seq"] = leader_bubble_seq
                        leader_bubble_seq += 1
                        # 原生 final 同样意味着本轮落定：重置累积 buffer
                        leader_round_text = ""
                    # Deliver the final content before announcing that the
                    # round is complete. Clients may stop consuming the stream
                    # as soon as processing_status(False) arrives.
                    await _broadcast_event(channel_id, session_id, parsed)
                    # 迭代预算耗尽打标：agent-core 收尾序列
                    # 已在域内完成（停成员/回池/总结轮），leader 帧只提案
                    # 干净终态；成员帧武装判死兜底。
                    if parsed.get("stop_reason") in ("max_rounds", "budget_total"):
                        if await _handle_budget_stop_frame(
                                parsed=parsed,
                                is_leader=is_leader,
                                chunk=chunk,
                                channel_id=channel_id,
                                session_id=session_id,
                                arbiter=arbiter,
                                round_id=round_id,
                        ):
                            # 收尾序列已级联停止成员，回合可即时收流
                            finish_after_final = True
                        continue
                    if not should_finish_round and is_leader:
                        # 零任务问答轮补判——team.completed 门禁
                        # 要求任务行存在（is_team_completed 条件①），消息制委派/
                        # 纯问答团从不建任务行，seen_team_events 又被成员状态帧
                        # 置位 → 没有任何终态帧、流永挂。settle 提案交裁决器。
                        outcome = await arbiter.propose(
                            {"source": ProposalSource.SETTLE},
                        )
                        _cancel_member_exhaustion_fallbacks_if_terminal(
                            outcome, session_id, round_id,
                        )
                        continue
                    if should_finish_round:
                        # 即时收尾（纯文本轮/workflow 完成）——提案裁决器
                        # （去重/打标/账本复位/错误史携带单点）
                        outcome = await arbiter.propose(
                            {"source": ProposalSource.INSTANT_FINAL},
                        )
                        _cancel_member_exhaustion_fallbacks_if_terminal(
                            outcome, session_id, round_id,
                        )
                        # 即时收尾只限「纯文本回合」：本轮无团队事件、无工具调用、
                        # 无成员产出，且收尾信号来自 task_completion（leader 任务真实
                        # 完成）——运行时暂停，下次发送 resume_from_pause 热恢复，不再
                        # 空转等 idle 超时。其余回合不断流：leader 先答、
                        # 成员后报的回合里成员收尾消息晚于主理人总结到达。
                        if _is_clean_text_round():
                            finish_after_final = True
                        # saw_tool_call/saw_teammate_output 原为
                        # 流级标记、跨轮不重置——某轮用过工具后，该流上后续所有
                        # 纯文本追问轮永远失去 finish_after_final 即时收尾资格，
                        # 流永挂、追问永远走 follow-up 旧流（帧带旧 request_id，
                        # 前端归属断链）。回合终态发出后即复位，下一轮重新评估。
                        saw_tool_call = False
                        saw_teammate_output = False
                    continue
                # 团队压缩事件落盘——boundary 记录是收尾分隔条的唯一来源，
                # 修复前团队链路只广播不落盘，重进会话/重启后压缩痕迹全丢。
                if _parsed_event_type == "context.compression_state":
                    _compression_member = getattr(chunk, "source_member", None)
                    _log_team_compression_event(
                        session_id,
                        round_id,
                        (
                            "leader"
                            if is_leader
                            else (str(_compression_member) if _compression_member else "unknown")
                        ),
                        parsed,
                    )
                    _compression_request_id, _request_id_source = (
                        _resolve_compression_request_id(
                            channel_id,
                            session_id,
                            fallback=request_id,
                        )
                    )
                    _persist_team_compression_state(
                        channel_id,
                        session_id,
                        round_id,
                        parsed,
                        request_id=_compression_request_id,
                        request_id_source=_request_id_source,
                        member_name=(
                            None
                            if is_leader or not _compression_member
                            else str(_compression_member)
                        ),
                    )
                await _broadcast_event(channel_id, session_id, parsed)
                # 事件驱动重评：团队状态帧到达即通知裁决器——
                # 重评标记判定、0.5s 去抖（trailing 补评不丢尾帧）、
                # 后台调度（不内联堵流）全在裁决器内
                if _parsed_event_type in _TEAM_BUILDING_EVENT_TYPES:
                    await arbiter.note_state_frame()

        # If stream ended without any chunks, broadcast an error event
        if received_chunks == 0:
            logger.warning(
                "[TeamHelpers] stream ended with no output: channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            # 零产出 + Runner 池中仍有 RUNNING 条目 =
            # REJECT_RUNNING 失同步（本地注册已清、agent-core 池在跑）——
            # 延迟拆除残留条目，让下一问冷重建；否则 idle 超时前每问都撞 REJECT。
            # pause 守卫（与流末强制终态兜底/settle 闸门同口径）：用户主动停止
            # （intent=pause）或 HITL 挂起时，池条目是「挂起可热恢复」的凭据
            # 而非失同步残留——拆了会丢暂停语义（resume_from_pause 上下文断链）。
            if await _runner_pool_has_running_team(session_id):
                _pause_in_progress_now = _pause_in_progress()
                if arbiter.has_pending_interaction or _pause_in_progress_now:
                    logger.info(
                        "[TeamHelpers] stale-entry teardown skipped "
                        "(pending_interaction=%s pause_in_progress=%s): "
                        "channel_id=%s session_id=%s",
                        arbiter.has_pending_interaction,
                        _pause_in_progress_now,
                        _resolve_channel_id(channel_id),
                        session_id,
                    )
                else:
                    logger.warning(
                        "[TeamHelpers] zero-output stream with RUNNING pool entry "
                        "(reject_running desync); scheduling stale-entry teardown: "
                        "channel_id=%s session_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                    )
                    _schedule_stale_running_entry_teardown(tm_, session_id)
            await _broadcast_event(
                channel_id,
                session_id,
                {
                    "event_type": "chat.error",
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
        stream_cancelled = True
        arbiter.note_stream_cancelled()
        logger.info(
            "[TeamHelpers] stream cancelled: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        raise
    except Exception as exc:
        logger.error(
            "[TeamHelpers] stream failed: channel_id=%s session_id=%s error=%s",
            _resolve_channel_id(channel_id),
            session_id,
            exc,
            exc_info=True,
        )
        error_text = exception_text(exc, fallback="team stream failed (no error detail)")
        # 流异常不可恢复：记入终态账本，finally 的 STREAM_END 提案带 error 收口，
        # 避免“有 chat.error 广播、但终态 processing_status 无 error”被前端当完成。
        arbiter.note_leader_error(error_text)
        try:
            await _broadcast_event(
                channel_id,
                session_id,
                {
                    "event_type": "chat.error",
                    "error": error_text,
                    "session_id": session_id,
                },
            )
        except asyncio.CancelledError:
            stream_cancelled = True
            raise
    finally:
        # 回合死亡探针/停摆看门狗随流回收（流结束=回合已有定论，不再需要补终态）；
        # 裁决器回收其静默窗/补评任务
        if death_probe_task is not None and not death_probe_task.done():
            death_probe_task.cancel()
        if stall_watchdog_task is not None and not stall_watchdog_task.done():
            stall_watchdog_task.cancel()
        arbiter.close()
        # Flush & close the stream trace logger if one was opened.
        if lg is not None:
            try:
                lg.flush()
            except Exception as e:
                logger.warning(f"TeamStreamLogger flush failed, error is {e}")
        try:
            if not stream_cancelled:
                # 流末收口提案（stream_end）：裁决器内部依序处理——去重（本轮
                # 已终态即否决）、挂起交互/pause 豁免、本流评估过 settle 则先试
                # settle 补发（发帧点四闸复查+复核+四岔）、否则强制补发
                # （复核 True 补干净、False/None 补带 error 不粉饰、撞未建立
                # 软岔干净收口/第四岔带 error 不级联——流已尽）。
                try:
                    await arbiter.propose({"source": ProposalSource.STREAM_END})
                except Exception:
                    # finally 内的补发失败不得遮蔽原异常、不得跳过后续
                    # 快照/team.completed 广播（cron watcher 收尾依赖）；
                    # CancelledError 不捕，取消语义不吞
                    logger.warning(
                        "[TeamHelpers] stream-end terminal proposal failed: "
                        "channel_id=%s session_id=%s round_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        round_id,
                        exc_info=True,
                    )
                # Broadcast team.completed so cron round watchers (both the
                # agent adapter's _wait_for_cron_team_round_events and the cron
                # scheduler's own round_state) can finalise when the stream
                # ends normally without a terminal event.  A cancelled stream
                # must not re-enter bounded waiter backpressure during cleanup.
                await _broadcast_team_state_snapshot(channel_id, session_id)
                try:
                    await _broadcast_event(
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
        finally:
            # 回合结束：撤掉本回合的成员耗尽兜底定时器（迟到 fire 不得跨回合
            # 误杀；按 round_id 限定，旧流收尾不撤新流刚武装的兜底）。
            _cancel_member_exhaustion_fallbacks(session_id, round_id)
            # Registry release must run even if cancellation arrives while a
            # normal stream is delivering its final snapshot.
            team_manager = get_team_manager(channel_id)
            team_manager.clear_pending_runtime(session_id)
            clear_active_runtime = getattr(team_manager, "clear_active_runtime", None)
            if callable(clear_active_runtime):
                clear_active_runtime(session_id)
            team_manager.pop_stream_task(session_id)


async def _consume_monitor_events(
        channel_id: str | None,
        session_id: str,
        monitor_handler: TeamMonitorHandler,
) -> None:
    """Consume monitor events in the background and broadcast them."""
    try:
        logger.info(
            "[TeamHelpers] monitor event loop started: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        async for event in monitor_handler.events():
            _persist_team_history_event(channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)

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
    seen_phase: dict[str, str] = {}
    seen_agent: dict[str, str] = {}
    spawned_members: set[str] = set()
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
                await _broadcast_event(channel_id, session_id, event)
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
                await _broadcast_event(channel_id, session_id, team_ev)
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


def _log_team_compression_event(
        session_id: str,
        round_id: int,
        member_name: str | None,
        payload: dict[str, Any],
) -> None:
    """团队压缩事件全状态日志（started=DEBUG，终态=INFO）。

    与 `_persist_team_compression_state` 的区别：这里覆盖 noop/skipped/failed
    等不会落盘的状态，并把前后 tokens/messages、节省比例、耗时与处理器
    一并打出，排查"为什么没压/压了多少"不需要再翻 agent-core 日志。
    """
    status = str(payload.get("status") or "").strip().lower()
    before = payload.get("before") if isinstance(payload.get("before"), dict) else {}
    after = payload.get("after") if isinstance(payload.get("after"), dict) else {}
    saved = payload.get("saved") if isinstance(payload.get("saved"), dict) else {}
    level = logging.DEBUG if status == "started" else logging.INFO
    logger.log(
        level,
        "[TeamHelpers] compression event: session_id=%s round_id=%s member=%s "
        "status=%s processor=%s op=%s before_tokens=%s before_messages=%s "
        "after_tokens=%s after_messages=%s saved_percent=%s duration_ms=%s "
        "summary_chars=%s error=%s",
        session_id,
        round_id,
        member_name or "leader",
        status or "unknown",
        payload.get("processor"),
        payload.get("operation_id"),
        before.get("tokens"),
        before.get("messages"),
        after.get("tokens"),
        after.get("messages"),
        saved.get("percent"),
        payload.get("duration_ms"),
        # 与落盘口径保持一致：compact_summary 才是压缩摘要正文
        len(str(payload.get("compact_summary") or "")),
        payload.get("error"),
    )


def _resolve_compression_request_id(
        channel_id: str | None,
        session_id: str,
        *,
        fallback: str | None,
) -> tuple[str | None, str]:
    """Resolve the current user-turn request id at compression-event time.

    Team streams are long-lived; the stream-start request id can lag behind the
    user turn that actually owns the compression. Prefer TeamManager's latest
    request id, then degrade explicitly to the stream-start id (or round_id to
    be supplied by the caller).
    """
    try:
        manager = get_team_manager(channel_id)
        getter = getattr(manager, "current_request_id", None)
        if callable(getter):
            current = getter(session_id)
            if current:
                return str(current), "session_current"
        logger.warning(
            "[TeamHelpers] compression boundary request_id unavailable from session; "
            "falling back to stream-start request_id: session_id=%s fallback=%s",
            session_id,
            fallback,
        )
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] compression boundary request_id lookup failed; "
            "falling back to stream-start request_id: session_id=%s fallback=%s error=%s",
            session_id,
            fallback,
            exc,
        )
    if fallback:
        return str(fallback), "stream_start_fallback"
    return None, "round_id_fallback"


def _persist_team_compression_state(
        channel_id: str | None,
        session_id: str,
        round_id: int,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
        request_id_source: str = "session_current",
        member_name: str | None = None,
) -> None:
    """团队链路 compression_state 落盘（修复前只广播不落盘 → 收尾分隔条永缺）。

    口径对齐单 agent 路径（interface._append_compact_history_from_payload）：
    只落成功压缩（compact_summary 非空、状态非 error/failed/skipped、无 error 字段）；
    成员帧把归因写进 compact_metadata.member_name，供历史回放分流到成员视图。

    request_id：当前用户轮 id。历史时间线按用户消息 request_id 归轮；团队
    链路曾误用 round_id，导致主对话/成员视图无法与该轮对齐，与通用链路
    形成双写后由主对话回放成无归因的四条记录。round_id 仅作
    排障信息保留在 stats 中。request_id_source 标注取值来源：
    session_current / stream_start_fallback / round_id_fallback。
    """
    summary_text = str(payload.get("compact_summary") or "").strip()
    status = str(payload.get("status") or "").strip().lower()
    if not summary_text or payload.get("error") or status in {"error", "failed", "skipped"}:
        return
    stats = {
        key: payload.get(key)
        for key in ("status", "phase", "processor", "model", "before", "after", "saved", "duration_ms")
        if key in payload
    }
    stats["round_id"] = round_id
    stats["request_id_source"] = request_id_source
    if member_name:
        stats["member_name"] = member_name
    append_compact_history_records(
        session_id=session_id,
        request_id=request_id or str(round_id),
        channel_id=_resolve_channel_id(channel_id),
        summary=summary_text,
        timestamp=time.time(),
        trigger="auto",
        stats=stats,
        mode="team",
        member_name=member_name,
    )
    logger.info(
        "[TeamHelpers] persisted team compression boundary: session_id=%s round_id=%s"
        " request_id=%s request_id_source=%s member=%s status=%s",
        session_id,
        round_id,
        request_id or str(round_id),
        request_id_source,
        member_name or "leader",
        status,
    )


def _persist_team_history_event(
        channel_id: str | None,
        session_id: str,
        event: dict[str, Any],
) -> None:
    """Persist team monitor events required by team.history.get panel restore."""
    evt_type = event.get("event_type")
    if evt_type not in {"team.member", "team.task", "team.message"}:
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
    elif evt_type == "team.message":
        # 团队动态（成员间通信）：只收 p2p/broadcast。落盘保留全文——同一事件
        # 只由本函数写历史，前端实时/历史按摘要去重的前提是两份文本一致；
        # 长度上限统一在 team.history.get 的 wire 层控制，不在落盘时截断。
        message_event_type = str(payload.get("type") or "").strip()
        if message_event_type not in {"team.message.p2p", "team.message.broadcast"}:
            return
        from_member = str(payload.get("from_member") or payload.get("member_name") or "").strip()
        if not from_member:
            return
        request_key = f"{from_member}-{message_event_type.rsplit('.', 1)[-1]}-{int(time.time() * 1000)}"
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


async def _register_human_inbound_hooks(
        channel_id: str | None,
        session_id: str,
        team_name: str,
) -> None:
    """为团队的全部人类成员注册 team→user 通知回调：消息抵达人类席位即广播
    team.human_prompt 帧（前端成员视图据此显示"待你回复"的问题）。

    幂等可重入（register 覆盖同名成员的旧回调）；human_agent 在运行时加入
    （/join）时由调用方再次调用本函数刷新注册。成员非人类/无运行时静默跳过。
    """
    from openjiuwen.core.runner.runner import GLOBAL_RUNNER
    from jiuwenswarm.agents.harness.team.team_manager import (
        _runner_team_runtime_manager,
    )

    if not team_name:
        return
    try:
        members = await query_team_human_members_for_join(session_id, team_name)
    except Exception:
        return
    human_names = [
        str(m.get("member_id") or "").strip()
        for m in members
        if isinstance(m, dict) and m.get("role") == "human_agent"
           and str(m.get("member_id") or "").strip()
    ]
    if not human_names:
        return
    runtime_mgr = _runner_team_runtime_manager(GLOBAL_RUNNER)
    for member_name in human_names:

        async def _on_inbound(event: Any, _member: str = member_name) -> None:
            await _broadcast_event(channel_id, session_id, {
                "event_type": "team.human_prompt",
                "session_id": session_id,
                "event": {
                    "type": "team.human_prompt",
                    "member_name": _member,
                    "prompt": str(getattr(event, "body", "") or ""),
                    "sender": str(getattr(event, "sender", "") or ""),
                    "message_id": str(getattr(event, "message_id", "") or ""),
                },
            })

        try:
            await runtime_mgr.register_human_agent_inbound(
                team_name=team_name,
                session_id=session_id,
                member_name=member_name,
                callback=_on_inbound,
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "[TeamHelpers] register human inbound failed: team=%s member=%s error=%s",
                team_name, member_name, exc,
            )


def _persist_member_final_output(
        channel_id: str | None,
        session_id: str,
        parsed: dict[str, Any],
) -> None:
    """成员子聊天框内容落盘：teammate chat.final 按 member_name 归因写入 session 历史。

    供前端刷新后从 chat.history 重放 memberOutputs（成员子聊天框跨刷新恢复）。
    chat.final 是该成员本轮全文快照，内容即正文。
    """
    if parsed.get("event_type") != "chat.final":
        return
    member_name = str(parsed.get("member_name") or "").strip()
    content = str(parsed.get("content") or "").strip()
    if not member_name or not content:
        return
    from jiuwenswarm.server.runtime.expert.expert_service import (
        current_expert_identity_extra,
    )

    timestamp = time.time()
    append_history_record(
        session_id=session_id,
        request_id=f"member-final-{member_name}-{int(timestamp * 1000)}",
        channel_id=_resolve_channel_id(channel_id),
        role="assistant",
        content=content,
        timestamp=timestamp,
        event_type="chat.final",
        # member_name 之外同时记会话当时绑定的专家身份（换团后历史归属仍准）
        extra={"member_name": member_name, **current_expert_identity_extra(session_id)},
        mode="team",
    )


# 与前端 tool-presentation.FILE_PATH_KEYS 对齐的路径字段名（用于成员工具记录
# 的产物/参考路径旁路提取，）
_TOOL_PATH_KEYS = (
    "file_path", "filePath", "filepath", "path", "target_file", "targetPath",
    "filename", "fileName", "file", "outputPath", "output_path", "save_path",
    "saved_path", "pdf_path", "image_path", "dest_path", "new_path",
)
# repr/文本形态（result 相位）里的 "key": "value" / 'key': 'value' 提取
_TOOL_PATH_RE = re.compile(
    r"[\"'](" + "|".join(_TOOL_PATH_KEYS) + r")[\"']\s*:\s*[\"']([^\"'\n]{1,512})[\"']"
)


def _looks_like_tool_path(value: str) -> bool:
    """路径形态粗判：含分隔符或扩展名；过滤普通文本值。"""
    if not value or len(value) > 512 or "\n" in value:
        return False
    if "/" in value or "\\" in value:
        return True
    return bool(re.search(r"\.[A-Za-z0-9]{1,8}$", value))


def _extract_tool_record_paths(args_raw: Any, result_text: str) -> list[str]:
    """从工具入参（dict/JSON 字符串）与结果文本里提取文件路径，有序去重、封顶 8 条。

    call 相位入参在截断前是完整的（dict 或 JSON 字符串）；result 相位结果是
    repr/文本形态，用正则提取。供概览面板产物/参考提取的旁路（content 截断后
    JSON 残缺时的结构化兜底）。
    """
    paths: list[str] = []

    def _push(value: Any) -> None:
        if not isinstance(value, str):
            return
        v = value.strip()
        if _looks_like_tool_path(v) and v not in paths and len(paths) < 8:
            paths.append(v)

    args = args_raw
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except (ValueError, TypeError):
            args = None
    if isinstance(args, dict):
        for key in _TOOL_PATH_KEYS:
            _push(args.get(key))
        for grouped in (args.get("files"), args.get("paths")):
            if isinstance(grouped, list):
                for item in grouped:
                    _push(item)
    if result_text:
        for match in _TOOL_PATH_RE.finditer(result_text):
            _push(match.group(2))
    return paths


def _persist_member_tool_event(
        channel_id: str | None,
        session_id: str,
        parsed: dict[str, Any],
) -> None:
    """成员工具事件归因落盘：teammate chat.tool_call/tool_result 按 member_name 写入
    session 历史，供成员视图的工具活动跨刷新恢复。工具结果内容截断防膨胀。"""
    event_type = parsed.get("event_type")
    if event_type not in ("chat.tool_call", "chat.tool_result"):
        return
    member_name = str(parsed.get("member_name") or "").strip()
    if not member_name:
        return
    tool_payload = parsed.get("tool_call") or parsed.get("tool_result") or {}
    if not isinstance(tool_payload, dict):
        tool_payload = {}
    # 字段两层取：chat.tool_result 的 tool_name/tool_call_id 在帧顶层，
    # chat.tool_call 的在 tool_call 子载荷里（parse_stream_chunk 两种形态）
    tool_name = str(
        parsed.get("tool_name")
        or tool_payload.get("tool_name") or tool_payload.get("name") or ""
    ).strip()
    if not tool_name:
        return
    tool_call_id = str(
        parsed.get("tool_call_id")
        or tool_payload.get("tool_call_id") or tool_payload.get("tool_id")
        or tool_payload.get("toolCallId") or ""
    ).strip()
    # content：result 相位存结果；call 相位存入参（成员视图展开详情重放用）
    if event_type == "chat.tool_call":
        args_raw = tool_payload.get("arguments") or tool_payload.get("args")
        result_text = (
            args_raw if isinstance(args_raw, str)
            else json.dumps(args_raw, ensure_ascii=False) if args_raw is not None
            else ""
        )
    else:
        args_raw = None
        result_text = str(tool_payload.get("result") or parsed.get("result") or "")
    # 路径字段在截断前单独提取入 extra（不截断）：write_file 等工具入参的
    # content 全文必超 512 被截断，残缺 JSON 让前端概览面板的产物/参考
    # 提取失路；tool_paths 作为结构化旁路兜底
    tool_paths = _extract_tool_record_paths(
        args_raw if event_type == "chat.tool_call" else None,
        result_text if event_type == "chat.tool_result" else "",
    )
    if len(result_text) > 512:
        result_text = result_text[:512] + "…"
    timestamp = time.time()
    append_history_record(
        session_id=session_id,
        request_id=f"member-tool-{member_name}-{tool_call_id or 'x'}-{int(timestamp * 1000)}",
        channel_id=_resolve_channel_id(channel_id),
        role="assistant",
        content=result_text,
        timestamp=timestamp,
        event_type=event_type,
        extra={
            "member_name": member_name,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            **({"tool_paths": tool_paths} if tool_paths else {}),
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

    async def _cleanup_evolution_rail() -> None:
        cleanup = getattr(rail, "cleanup_background_tasks", None)
        if cleanup is None:
            return
        try:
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
            if not rail.signal_trigger and not rail.review_trigger:
                if active_cycle_request_id is not None:
                    await push_evolution_status(
                        push_context,
                        build_evolution_status_update(
                            request_id=active_cycle_request_id,
                            status="end",
                            stage=TEAM_EVOLUTION_HIDDEN_STAGE,
                            message="",
                        ),
                        build_server_push_message,
                    )
                await _cleanup_evolution_rail()
                return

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
                parse_stream_chunk=parse_stream_chunk,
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
