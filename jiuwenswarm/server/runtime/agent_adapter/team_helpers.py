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
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.paths import (
    get_agent_teams_home,
    independent_member_workspace,
    team_home,
)
from openjiuwen.agent_teams.runtime import RunActionKind
from openjiuwen.agent_teams.runtime.background_task_controller import BackgroundTaskController
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.agent_teams.schema.status import ExecutionStatus
from openjiuwen.agent_teams.monitor import TeamMonitor, TeamStreamLogger
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.common.logging import server_logger, team_logger
from openjiuwen.core.session.agent_team import create_agent_team_session
from openjiuwen.harness import DeepAgent
from agent_gateway.common.mode_matrix import (
    NEW_TEAM_CODE_NORMAL,
    NEW_TEAM_DESIGN,
    NEW_TEAM_WORK_NORMAL,
    base_mode_without_plan,
    canonicalize_mode_text,
    is_team_plan_mode,
)
from agent_gateway.common.session_message import with_cross_session_history_metadata
from jiuwenswarm.agents.harness.team.round_completion import TeamRoundCompletion

from jiuwenswarm.server.runtime.session.history_io import (
    TEAM_GOAL_LIMIT_NOTICE, drain_history_io, run_history_io, run_stream_parser, stream_chunk_writes_history,
)
from jiuwenswarm.agents.harness.team import TeamManager, get_team_manager
from jiuwenswarm.agents.harness.team.team_manager import TEAM_EVENT_QUEUE_MAXSIZE
from jiuwenswarm.agents.harness.team.member_status import is_departed_member
from jiuwenswarm.agents.harness.common.tools.session_messaging_toolkit import (
    SessionMessagingRoute,
    session_messaging_route_context,
    with_session_messaging_route,
)
from jiuwenswarm.agents.harness.code.prompt.plan_approval import PLAN_MODE_EXITED_EVENT_TYPE
from jiuwenswarm.agents.harness.code.rails.code_agent_mode_rail import exit_plan_result_succeeded
from jiuwenswarm.common.log_preview import DEFAULT_PREVIEW_MAX_CHARS, preview_text
from jiuwenswarm.common.permission_mode import read_permission_selection
from jiuwenswarm.common.paths import get_agent_skills_dir
from jiuwenswarm.common.model_error_messages import is_rejected_model_api_key
from jiuwenswarm.common.utils import mask_sensitive
from jiuwenswarm.common.config import (
    coerce_config_bool,
    get_config,
    get_skill_evolution_enabled,
    selects_login_model,
)
from jiuwenswarm.common.chat_final import FINAL_MODE_PATCH_SEGMENT
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.agents.harness.team.handlers.base_monitor_handler import (
    BaseMonitorHandler,
    monitor_team_agent,
)
from jiuwenswarm.agents.harness.team.handlers.workflow_monitor_handler import WorkflowMonitorHandler
from jiuwenswarm.agents.harness.team.handlers.workflow_state import WorkflowRunState
from jiuwenswarm.server.runtime.session.lifecycle import raw_metadata
from jiuwenswarm.server.runtime.session.session_metadata import (
    build_server_push_message,
    commit_session_permission_selection,
    get_session_metadata,
    increment_session_round_count,
    update_session_metadata,
)
from jiuwenswarm.server.runtime.session.session_history import (
    append_history_record,
    resolve_final_record_timestamp,
)
from jiuwenswarm.agents.harness.team.handlers.team_monitor_handler import TeamMonitorHandler
from jiuwenswarm.server.utils.stream_utils import (
    decode_stream_chunk as parse_stream_chunk,
    normalize_occupancy_rate,
)
from jiuwenswarm.agents.harness.team.rails.team_leader_trace_name import TRACE_AGENT_NAME_KEY
from jiuwenswarm.server.runtime.agent_adapter.user_turn import TEAM_USER_TURN_KEY, UserTurn
from jiuwenswarm.common.schema.agent import AgentResponseChunk
from jiuwenswarm.extensions_v2.event_types.context_usage import (
    MODEL_USAGE_COUNTERS,
    TEAM_LEADER_MODEL_USAGE_FIELD,
    ContextUsageUpdate,
    notify_context_usage,
)
from jiuwenswarm.runtime.session_input import SessionInputMode, resolve_session_input_mode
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
_SESSION_BUDGET_STATE_KEY = "session_budget"
_SESSION_SWARMFLOW_CONFIG_KEY = "session_swarmflow_config"
_SESSION_TEAM_DISPATCH_MODE_KEY = "session_team_dispatch_mode"
_TEAM_DISPATCH_MODES = frozenset({"autonomous", "scheduled"})
_SESSION_TEAM_BOOTSTRAP_MODE_KEY = "session_team_bootstrap_mode"
_TEAM_BOOTSTRAP_MODES = frozenset({"leader", "framework"})
_SESSION_TEAM_ENABLE_HITT_KEY = "session_team_enable_hitt"
_SESSION_TEAM_LEADER_HARNESS_KEY = "session_team_leader_harness"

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
# Worst observed teardown (14 members stopping) runs ~30 s inside Runner.pause
# plus the stream exit and drain; input waiting on a teardown gets this
# budget instead of the 10 s interact-retry deadline.
_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC = 60.0
_TEAM_HEARTBEAT_SERVICE: ContextVar[Any | None] = ContextVar(
    "team_heartbeat_service",
    default=None,
)
# The team stream runs in a child task. create_task copies this context, so
# runtime_ready can see the request that started the round.
_TEAM_STREAM_REQUEST: ContextVar[Any | None] = ContextVar(
    "team_stream_request",
    default=None,
)


def bind_team_heartbeat_service(service: Any | None) -> Token[Any | None]:
    """Bind AgentServer's request-scoped Heartbeat service for Team admission."""
    return _TEAM_HEARTBEAT_SERVICE.set(service)


def reset_team_heartbeat_service(token: Token[Any | None]) -> None:
    """Restore the previous request-scoped Heartbeat service binding."""
    _TEAM_HEARTBEAT_SERVICE.reset(token)


def _new_team_event_queue() -> asyncio.Queue:
    return asyncio.Queue(maxsize=TEAM_EVENT_QUEUE_MAXSIZE)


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
        # best-effort enrichment：分类失败不得阻断控制 RPC，按 not found 返回
        team_logger.warning(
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


def _safe_team_path_segment(value: str, fallback: str = "_") -> str:
    """Sanitize a value into one path segment for team workspace paths."""
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "").strip())
    normalized = normalized.strip("._-")
    return normalized[:96] or fallback


def _bound_agent_group_denial(session_id: str) -> str | None:
    """已绑定的专家团不在本次展开里时，返回拒绝原因。

    没有绑定、或本次展开仍包含该专家团时返回 None。个人版展开判断直接放行。
    """
    metadata = get_session_metadata(session_id, cache_bust=True)
    if not isinstance(metadata, dict):
        return None
    name = str(metadata.get("agent_group_name") or "").strip()
    if not name:
        return None
    from jiuwenswarm.enterprise.capabilities.experts.request_packages import require_allowed

    try:
        require_allowed("agent_group", name)
    except ValueError as exc:
        return str(exc)
    return None


def _resolve_agent_group_selection(
    *,
    session_id: str,
    params: dict[str, Any] | None,
    is_first_request: bool,
) -> tuple[str | None, bool]:
    """Resolve the immutable AgentGroup selection for one Team session.

    Returns ``(name, needs_persist)``.  A missing request field inherits the
    session binding.  Empty/non-string values and attempts to switch an active
    Team are rejected before any package is loaded.
    """
    metadata = get_session_metadata(session_id, cache_bust=True)
    stored = str(metadata.get("agent_group_name") or "").strip()
    has_request_value = isinstance(params, dict) and "agent_group_name" in params
    if not has_request_value:
        return (stored or None), False

    raw_name = params.get("agent_group_name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError("agent_group_name must be a non-empty string")
    requested = raw_name.strip()
    if stored and requested != stored:
        raise ValueError(
            f"agent_group_name cannot be changed for this Team session: "
            f"{stored!r} -> {requested!r}"
        )
    if not stored and not is_first_request:
        raise ValueError(
            "agent_group_name can only be selected when the Team is first built"
        )
    return requested, not stored


def _resolve_team_skill_selection(
    params: dict[str, Any] | None,
    *,
    agent_group_name: str | None = None,
) -> list[str] | None:
    """Normalize the optional Team-wide Skill selection from ``chat.send``.

    ``None`` means the request omitted ``skills`` and must not change the
    Team's persisted visibility. For a plain Team, an explicit empty list
    clears the Team-level selection (the visibility layer then inherits the
    library), while a non-empty list replaces it. AgentGroup Teams reject
    non-empty selections and treat an empty list as a no-op so their packaged
    Skills and existing visibility remain untouched.

    Args:
        params: Raw ``chat.send`` params.
        agent_group_name: Effective AgentGroup, including the session binding
            when the current request omits ``agent_group_name``.

    Returns:
        ``None`` when omitted or empty for an AgentGroup Team, otherwise a
        de-duplicated list preserving the frontend's order.

    Raises:
        ValueError: ``skills`` is invalid, or an AgentGroup Team requests an
            additional Skill selection.
    """
    if not isinstance(params, dict) or "skills" not in params:
        return None
    raw_skills = params.get("skills")
    if not isinstance(raw_skills, list):
        raise ValueError("skills must be a list of non-empty strings")
    if agent_group_name:
        if raw_skills:
            raise ValueError(
                "skills cannot be selected when an agent_group_name is selected or bound"
            )
        return None

    # Keep Team chat.send validation aligned with the visibility RPC instead
    # of accepting a path-like name that could never identify a library Skill.
    from jiuwenswarm.server.runtime.skill.skill_manager import _validate_skill_name

    selected: list[str] = []
    seen: set[str] = set()
    for raw_name in raw_skills:
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError("skills must be a list of non-empty strings")
        name = _validate_skill_name(raw_name.strip())
        if name not in seen:
            selected.append(name)
            seen.add(name)
    return selected


def _validate_installed_team_skills(skill_names: list[str]) -> None:
    """Require every selected Team Skill to be installed and executable."""
    if not skill_names:
        return

    skills_root = get_agent_skills_dir().expanduser().resolve()
    missing: list[str] = []
    for name in skill_names:
        try:
            skill_dir = (skills_root / name).resolve(strict=True)
            skill_dir.relative_to(skills_root)
        except (OSError, ValueError):
            missing.append(name)
            continue
        if not skill_dir.is_dir() or not (skill_dir / "SKILL.md").is_file():
            missing.append(name)
    if missing:
        joined = ", ".join(repr(name) for name in missing)
        raise ValueError(f"team skill not installed: {joined}")

    from jiuwenswarm.server.runtime.skill import load_execution_disabled_skills

    disabled = sorted(set(skill_names).intersection(load_execution_disabled_skills()))
    if disabled:
        joined = ", ".join(repr(name) for name in disabled)
        raise ValueError(f"team skill is disabled: {joined}")


async def _apply_team_skill_selection(
    *,
    team_manager: Any,
    session_id: str,
    team_spec: Any,
    skill_names: list[str] | None,
) -> None:
    """Persist an explicit Skill selection at Team scope and refresh live rails.

    Team and member Skill rails already compose the Team visibility document
    into their effective view. Writing that one authoritative document makes
    the selection available to the leader and every teammate without copying
    Skill packages or changing ``agent-core``.
    """
    if skill_names is None:
        return
    _validate_installed_team_skills(skill_names)

    build_context = getattr(team_spec, "build_context", None)
    visibility_path = str(
        getattr(build_context, "team_skill_visibility_path", "") or ""
    ).strip()
    team_name = str(getattr(team_spec, "team_name", "") or "").strip()
    if not visibility_path or not team_name:
        raise ValueError("Team Skill visibility path is unavailable")

    from openjiuwen.agent_teams.skill.file_lock import FileLockTimeout
    from openjiuwen.agent_teams.skill.visibility import SCOPE_TEAM, set_skill_visibility

    try:
        await asyncio.to_thread(
            set_skill_visibility,
            visibility_path,
            scope=SCOPE_TEAM,
            entity_id=team_name,
            allow=skill_names,
            # A frontend selection is an explicit Team-level enable decision.
            # Member- or process-level deny rules still retain their precedence.
            deny=[],
        )
    except FileLockTimeout as exc:
        raise ValueError("Team Skill configuration is busy, please try again") from exc
    except OSError as exc:
        raise ValueError(f"failed to persist Team Skill selection: {exc}") from exc

    reload_views = getattr(team_manager, "reload_team_skill_views", None)
    if callable(reload_views):
        try:
            await reload_views(session_id)
        except Exception as exc:  # noqa: BLE001
            # Providers re-read visibility metadata on the next call; the eager
            # reload is only a latency optimization for already-running rails.
            logger.warning(
                "[TeamHelpers] eager Team Skill reload failed: session_id=%s error=%s",
                session_id,
                exc,
            )
    logger.info(
        "[TeamHelpers] applied Team Skill selection: session_id=%s team=%s skills=%s",
        session_id,
        team_name,
        skill_names,
    )


def _team_hide_teammate_enabled() -> bool:
    """Return whether non-leader teammate frames should be filtered out in team mode."""
    return os.environ.get(_HIDE_TEAMMATE_ENV_KEY, "").strip().lower() == "true"


def _is_teammate_permission_card(parsed: dict[str, Any] | None) -> bool:
    """Return whether a parsed frame is a user-visible teammate permission card."""
    return (
        isinstance(parsed, dict)
        and parsed.get("event_type") == "chat.ask_user_question"
        and parsed.get("source") == "permission_interrupt"
    )

# reason -> (frontend detail_key, English fallback for logs / old clients)
_INTERACT_REASON_ERROR_MAP: dict[str, tuple[str, str]] = {
    "not_active": (
        "teams.errors.interact.notActive",
        "Team is initializing, please try again later",
    ),
    "session_mismatch": (
        "teams.errors.interact.sessionMismatch",
        "Session state mismatch, please refresh and retry",
    ),
    "gate_closed": (
        "teams.errors.interact.gateClosed",
        "Team is shutting down, please try again later",
    ),
    "unknown_human_agent": (
        "teams.errors.interact.unknownHumanAgent",
        "Member not found, please check the name. "
        "Note: $ only addresses human members; "
        "to reach an AI member, use @member_name instead.",
    ),
    "human_agent_not_enabled": (
        "teams.errors.interact.humanAgentNotEnabled",
        "Human members are not enabled for this team, so $ cannot address a member. "
        "To reach an AI member, use @member_name instead.",
    ),
    "no_team_backend": (
        "teams.errors.interact.noTeamBackend",
        "Team backend not ready, please try again later",
    ),
    "agent_unavailable": (
        "teams.errors.interact.agentUnavailable",
        "Target member not available, please check the member name",
    ),
    "model_switch_busy": (
        "teams.errors.interact.modelSwitchBusy",
        "Members of the team are still executing, so the model cannot be switched yet. "
        "Send the message again once the team has stopped.",
    ),
    "model_switch_failed": (
        "teams.errors.interact.modelSwitchFailed",
        "The model could not be switched. The team was left unchanged. "
        "Pause the team, then send the message again.",
    ),
}
_INTERACT_REASON_DEFAULT_DETAIL_KEY = "teams.errors.interact.sendFailed"
_INTERACT_REASON_DEFAULT_ERROR = "Failed to send message, please try again later"


def _interact_chat_error_fields(reason: str | None) -> dict[str, str]:
    """Build chat.error fields for a team interact rejection reason."""
    normalized = str(reason or "").strip()
    mapped = _INTERACT_REASON_ERROR_MAP.get(normalized)
    if mapped is None:
        return {
            "error": _INTERACT_REASON_DEFAULT_ERROR,
            "detail_key": _INTERACT_REASON_DEFAULT_DETAIL_KEY,
            "reason": normalized,
        }
    detail_key, error = mapped
    return {
        "error": error,
        "detail_key": detail_key,
        "reason": normalized,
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
    if normalized in {"agent_unavailable", "gate_closed", "not_active"}:
        return True
    return normalized.startswith("deliver_to_leader_failed:")


@dataclass(slots=True)
class _FollowupInteractBoundaryResult:
    """Result of delivering a follow-up across a runtime boundary."""

    success: bool
    reason: str | None
    first_request_ready: bool


def _team_input_run_context(
    request: Any, *, include_messaging_route: bool = True, trace_name: str | None = None,
) -> dict[str, Any] | None:
    """Build the invocation-scoped context consumed by Team leader rails."""
    context = _team_messaging_context(request) if include_messaging_route else None
    if trace_name:
        context = dict(context or {})
        context["extra"] = {**context.get("extra", {}), TRACE_AGENT_NAME_KEY: trace_name}
    return context


def _team_messaging_context(request: Any) -> dict[str, Any]:
    inherited = session_messaging_route_context(request) or {}
    try:
        hop_count = max(0, int(inherited.get("hop_count") or 0))
    except (TypeError, ValueError):
        hop_count = 0
    route = SessionMessagingRoute(
        session_id=str(getattr(request, "session_id", "") or "").strip(),
        request_id=str(getattr(request, "request_id", "") or "").strip(),
        user_id=str(getattr(request, "user_id", "") or "").strip(),
        chain_id=str(inherited.get("chain_id") or "").strip(),
        parent_message_id=str(inherited.get("message_id") or "").strip(),
        hop_count=hop_count,
    )
    from jiuwenswarm.agents.harness.common.memory.channel_access import (
        with_memory_access,
    )

    routed_inputs = with_session_messaging_route({}, route)
    routed_inputs = with_memory_access(routed_inputs, getattr(request, "metadata", None) or {})
    run = routed_inputs.get("run")
    if not isinstance(run, dict):
        return {}
    context = run.get("context")
    return dict(context) if isinstance(context, dict) else {}


async def _interact_with_team_context(
    team_manager: Any,
    session_id: str,
    query: Any,
    *,
    run_context: object | None,
) -> tuple[bool, str | None]:
    """Interact while preserving compatibility with context-free callers."""
    if run_context is None:
        return await team_manager.interact(session_id, query)
    return await team_manager.interact(
        session_id,
        query,
        run_context=run_context,
    )


def _add_team_waiter(
    team_manager: Any,
    session_id: str,
    request_id: str,
    request_queue: asyncio.Queue,
    *,
    exclusive: bool = False,
    generation: int | None,
    attach_only: bool = False,
) -> None:
    """Register a waiter with generation data when Runtime supplied it."""
    team_manager.add_waiter(
        session_id,
        request_id,
        request_queue,
        exclusive=exclusive,
        generation=generation,
        attach_only=attach_only,
    )


def _remove_team_waiter(
    team_manager: Any,
    session_id: str,
    request_id: str,
    *,
    generation: int | None,
) -> None:
    """Remove a waiter without widening the legacy manager contract."""
    team_manager.remove_waiter(
        session_id,
        request_id,
        generation=generation,
    )


def _has_team_stream_task(
    team_manager: Any,
    session_id: str,
    *,
    generation: int | None,
) -> bool:
    """Check stream ownership using generation data when available."""
    return bool(team_manager.has_stream_task(session_id, generation=generation))


async def _release_team_round(
    team_manager: Any,
    session_id: str,
    request_id: str,
    *,
    generation: int | None,
) -> None:
    """Release one round with optional generation fencing."""
    await team_manager.release_round(
        session_id,
        request_id,
        generation=generation,
    )


def _begin_team_manager_round(
    team_manager: Any,
    session_id: str,
    request_id: str,
    *,
    release_admission: Callable[[], Awaitable[None]] | None,
    defer_terminal_release: bool = False,
    terminal_armed: bool,
    allow_reattributed_idle: bool = False,
    generation: int | None,
) -> None:
    """Begin round ownership with optional generation fencing."""
    kwargs: dict[str, Any] = {
        "release_admission": release_admission,
        "defer_terminal_release": defer_terminal_release,
        "terminal_armed": terminal_armed,
        "generation": generation,
    }
    if allow_reattributed_idle:
        kwargs["allow_reattributed_idle"] = True
    team_manager.begin_round(
        session_id,
        request_id,
        **kwargs,
    )


def _register_team_stream_task(
    team_manager: Any,
    session_id: str,
    stream_task: asyncio.Task,
    *,
    generation: int | None,
) -> None:
    """Register producer ownership with optional generation fencing."""
    team_manager.register_stream_task(
        session_id,
        stream_task,
        generation=generation,
    )
    # The registered stream task is the worker-side proof that a run is
    # alive; the keepalive renews the session lease while the run stays
    # suspended (e.g. human approval) with no traffic to warm it
    # (B_20261219_1800).
    from jiuwenswarm.extensions.runtime_management_extension.run_keepalive import (
        ensure_run_keepalive,
    )

    ensure_run_keepalive()


def _pop_team_stream_task(
    team_manager: Any,
    session_id: str,
    *,
    generation: int | None,
) -> None:
    """Pop producer ownership with optional generation fencing."""
    team_manager.pop_stream_task(session_id, generation=generation)


def _team_round_is_draining(team_manager: Any, session_id: str) -> bool:
    """Whether an owned teardown window holds new team input.

    Core closes the interact gate only after the runner finished finalize,
    while Swarm-side markers survive until the producer's own finally exits,
    so during that window a follow-up is admitted by the still-open gate and
    then fails against the stopped leader. Only teardowns with an explicit
    owner hold the admission barrier: a pause request for its whole
    processing, the cron round handoff in finish_cron_stream, and a fenced
    stop in stop_session_runtime. The stream/round shape is deliberately NOT
    consulted: a persistent stream parks released rounds between messages by
    design (team.idle keeps the stream open for the next message to wake),
    so waiting on that shape would deadlock a stream that is waiting for
    this very message.
    """
    is_stop_pending = getattr(team_manager, "is_request_stop_pending", None)
    wait_for_stop = getattr(team_manager, "wait_for_request_stop", None)
    if not (callable(is_stop_pending) and callable(wait_for_stop)):
        # Managers without the admission hold mechanism degrade to the
        # legacy direct delivery attempts.
        return False
    return bool(is_stop_pending(session_id))


async def _await_team_round_teardown(
    team_manager: Any,
    session_id: str,
    *,
    timeout_sec: float,
) -> bool:
    """Wait for a draining round's teardown. False when the budget ran out."""
    wait_for_stop = getattr(team_manager, "wait_for_request_stop", None)
    if not callable(wait_for_stop):
        return True
    try:
        await asyncio.wait_for(wait_for_stop(session_id), timeout=timeout_sec)
    except asyncio.TimeoutError:
        return False
    return True


async def _deliver_followup_interact_across_boundary(
    team_manager: Any,
    session_id: str,
    query: Any,
    *,
    initial_reason: str | None = None,
    timeout_sec: float = _FOLLOWUP_INTERACT_BOUNDARY_TIMEOUT_SEC,
    poll_interval_sec: float = _FOLLOWUP_INTERACT_POLL_INTERVAL_SEC,
    run_context: object | None = None,
) -> _FollowupInteractBoundaryResult:
    """Deliver a follow-up until interact succeeds or the session becomes first-run ready."""
    deadline = time.monotonic() + max(0.0, timeout_sec)
    sleep_sec = max(0.01, poll_interval_sec)
    last_reason = initial_reason
    while True:
        # Check the teardown hold BEFORE runtime presence: a pause clears the
        # runtime markers while its drain and terminal push still run, so a
        # presence check that runs first would reclassify the message and
        # start a new round inside the pause tail.
        if _team_round_is_draining(team_manager, session_id):
            # The old round's producer is exiting and its leader can no longer
            # accept input: stop delivering and wait for the teardown, then
            # hand the message to the resume or new-round path.
            drained = await _await_team_round_teardown(
                team_manager,
                session_id,
                timeout_sec=_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC,
            )
            if not drained:
                return _FollowupInteractBoundaryResult(
                    success=False,
                    reason=last_reason or "gate_closed",
                    first_request_ready=False,
                )
            # The teardown consumed real wall time, so the interact retries
            # get a fresh budget instead of a deadline the wait already spent.
            deadline = time.monotonic() + max(0.0, timeout_sec)
            continue
        if not await _team_session_has_runtime(team_manager, session_id):
            return _FollowupInteractBoundaryResult(success=False, reason=last_reason, first_request_ready=True)
        if time.monotonic() >= deadline:
            break
        success, reason = await _interact_with_team_context(
            team_manager,
            session_id,
            query,
            run_context=run_context,
        )
        if success:
            return _FollowupInteractBoundaryResult(success=True, reason=None, first_request_ready=False)
        last_reason = reason
        if not _is_followup_delivery_boundary_reason(reason):
            return _FollowupInteractBoundaryResult(success=False, reason=reason, first_request_ready=False)
        await asyncio.sleep(sleep_sec)
    first_request_ready = not await _team_session_has_runtime(team_manager, session_id)
    return _FollowupInteractBoundaryResult(
        success=False,
        reason=last_reason,
        first_request_ready=first_request_ready,
    )


TEAM_PREPARED_TURN_KEY = "team_prepared_turn"
_TEAM_PERMISSION_CARD = "_team_permission_card"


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
    permission_card = event.pop(_TEAM_PERMISSION_CARD, None)
    if permission_card is not None:
        metadata[_TEAM_PERMISSION_CARD] = permission_card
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
    interrupt_input: Any | None = None
    error_chunks: list[AgentResponseChunk] | None = None


@asynccontextmanager
async def _team_storage_context():
    """Keep spawned members and recovered checkpoints under the request tenant."""
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise():
        yield
        return
    from openjiuwen.agent_teams.paths import (
        reset_task_openjiuwen_home,
        set_task_openjiuwen_home,
    )

    from jiuwenswarm.common.paths import get_workspace_root_dir

    token = set_task_openjiuwen_home(get_workspace_root_dir())
    try:
        yield
    finally:
        reset_task_openjiuwen_home(token)


def _pending_team_answer(session_id: str, params: dict) -> bool:
    """Only the SDK can match the interrupt and consume its member-bound checkpoint."""
    from jiuwenswarm.enterprise import is_enterprise

    if not is_enterprise() or params.get("source") != "permission_interrupt":
        return False
    call_id = params.get("request_id")
    if not isinstance(call_id, str) or not call_id:
        return False
    if not params.get("interrupt_id") or not params.get("answers"):
        return False
    from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.adapter import (
        existing_session_store,
    )
    from jiuwenswarm.server.runtime.team_recovery import pending_tool_cards

    store = existing_session_store(session_id)
    cards = pending_tool_cards(session_id)
    if store is not None:
        cards.extend(store.pending_team_cards(session_id))
    for card in cards:
        if card["request_id"] == call_id and card["interrupt_id"] == params["interrupt_id"]:
            return True
    return False


async def _prepare_first_team_request(
    *,
    team_manager: Any,
    session_id: str,
    channel_id: str | None,
    request_id: str,
    query: Any,
    allow_cold_ask_user_resume: bool = False,
) -> _FirstTeamRequestPreparation:
    """Apply first-request preprocessing shared by cold starts and fallback starts."""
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

        if allow_cold_ask_user_resume:
            logger.warning(
                "[TeamHelpers] interactive input will cold-resume team runtime: "
                "channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            return _FirstTeamRequestPreparation(
                recovered_runtime=False,
                query="",
                hide_dm=hide_dm,
                debug=debug,
                interrupt_input=query,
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
            _team_processing_done_chunk(
                request_id,
                channel_id,
                session_id,
                original_event="chat.error",
                reason="no_active_team_runtime",
            ),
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

    if isinstance(query, dict) and query.get("type") == "group_chat":
        return _FirstTeamRequestPreparation(
            recovered_runtime=False, query=query, hide_dm=False, debug=False, error_chunks=None,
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
    ready_team_name: str,
    activation_kind: str | None,
    team_leader_identity: dict[str, Any] | None = None,
) -> None:
    """Persist team identity when a team runtime becomes ready."""
    metadata = (
        get_session_metadata(session_id, cache_bust=True)
        if team_leader_identity is not None
        else get_session_metadata(session_id)
    )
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

    # 只持久化 team 身份（team_name），不碰 metadata.mode：这里历史上写死
    # mode="team" 传给 update_session_metadata，会把 chat 轮次刚落盘的
    # team.work.plan / team.work.normal 盖回光杆 "team"，制造 session.plan_status
    # 等按 metadata.mode 判定 plan 的读取方读到误报 false 的空窗。会话的真实
    # mode 由 sync_session_request_metadata / append_history_record 按每轮请求维护。
    metadata_kwargs: dict[str, Any] = {
        "session_id": session_id,
        "channel_id": _resolve_channel_id(channel_id),
        "team_name": ready_team_name,
    }
    if team_leader_identity is not None:
        metadata_kwargs.update(
            team_leader_identity=team_leader_identity,
            cache_bust=True,
            sync_write=True,
        )
    update_session_metadata(**metadata_kwargs)


def _attach_team_leader_identity(
    parsed: dict[str, Any],
    identity: dict[str, Any] | None,
) -> dict[str, Any]:
    """Add the optional snapshot only to the existing runtime-ready event."""
    if identity is not None and parsed.get("event_type") == "team.runtime_ready":
        parsed["team_leader_identity"] = dict(identity)
    return parsed


def persist_workflow_runs(
    runs: dict[str, WorkflowRunState],
    session_id: str,
    session_budget: dict | None = None,
) -> None:
    """Persist WorkflowRunState dict (and optionally the session budget) to session metadata.

    ``session_budget`` MUST ride on the same read-modify-write as the runs:
    persisting them via two separate calls makes each one ``cache_bust``-read
    the disk before the other's async-queued write is flushed, so the second
    write replaces the whole file carrying the FIRST one's stale runs — a
    lost update that freezes ``workflow_runs`` on the checkpoint (observed
    as a stopped workflow restoring as still-running).
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    runs_data = {run_id: run_state.model_dump() for run_id, run_state in runs.items()}
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        # Do not blindly write back after a failed read (e.g. a concurrent
        # write window): the write replaces the whole file and would erase
        # session_id/title. Skip this persist; the next delta retries.
        logger.warning(
            "[TeamHelpers] skipping workflow_runs persist: failed to read "
            "session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_WORKFLOW_RUNS_STATE_KEY] = runs_data
    fields = {_WORKFLOW_RUNS_STATE_KEY}
    if session_budget is not None:
        metadata[_SESSION_BUDGET_STATE_KEY] = session_budget
        fields.add(_SESSION_BUDGET_STATE_KEY)
    # Synchronous, field-merged: the end-of-turn metadata sync reads disk and
    # replaces the whole file, so a checkpoint still sitting in the async queue
    # is rolled back — a completed run then restores as "running 19/19".
    _enqueue_write(session_id, metadata, sync_write=True, merge_fields=frozenset(fields))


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


def _normalize_recovered_runs(
    runs: dict[str, WorkflowRunState] | None, session_id: str,
) -> dict[str, WorkflowRunState] | None:
    """Normalize disk-restored runs after cold start.

    A crash leaves runs ``running`` in the snapshot although no events will
    ever arrive; park every non-terminal run to ``paused`` and mark it
    ``recovered`` — the controller registries are empty after a restart, so
    the tree-view buttons are greyed and only the leader (launch plane via
    advisory) can resume it.
    """
    if not runs:
        return runs
    changed = False
    for run in runs.values():
        if not run.is_terminal:
            # Park the whole run through pause semantics, not the run-level
            # status alone: the run's running phases and agents follow it to
            # paused, so a parked run card never carries a phase still
            # spinning as running under it.
            changed = run.pause_if_running() or changed
            if not run.recovered:
                run.recovered = True
                changed = True
    if changed:
        persist_workflow_runs(runs, session_id)
    return runs


def persist_session_budget(session_id: str, snapshot: dict) -> None:
    """Persist the session-wide (leader-shared) budget snapshot to session metadata.

    The session budget is team-scoped and shared across every run, so it lives in
    metadata alongside ``workflow_runs`` (NOT inside any single run's journal).
    ``snapshot`` is ``{total, spent, remaining, scope, exhausted}``. No-op when the
    metadata read fails (mirrors ``persist_workflow_runs``).
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        logger.warning(
            "[TeamHelpers] skipping session_budget persist: failed to read "
            "session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_SESSION_BUDGET_STATE_KEY] = snapshot
    _enqueue_write(
        session_id, metadata, sync_write=True, merge_fields=frozenset({_SESSION_BUDGET_STATE_KEY}),
    )


def restore_session_budget(session_id: str) -> dict | None:
    """Restore the session-wide budget snapshot from session metadata, or None."""
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata
    metadata = _read_metadata(session_id, cache_bust=True)
    snapshot = metadata.get(_SESSION_BUDGET_STATE_KEY)
    return snapshot if isinstance(snapshot, dict) else None


def persist_session_swarmflow_config(session_id: str, config: dict) -> None:
    """Persist session-level swarmflow config to session metadata.

    ``config`` is ``{enable_swarmflow: bool, swarmflow_budget: int | None}``.
    Mirrors persist_session_budget (read-modify-write, no-op on read failure).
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
    # Synchronous, single-field merge: the agent_group binding that follows on a
    # first build reads disk (cache_bust) and replaces the whole file, so a config
    # still sitting in the async queue is lost and the toggle vanishes on the next
    # session switch. Merging also keeps us from rolling back fields written by
    # async writers we could not see on disk yet.
    _enqueue_write(
        session_id,
        metadata,
        sync_write=True,
        merge_fields=frozenset({_SESSION_SWARMFLOW_CONFIG_KEY}),
    )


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


def _cap_budget(user_budget, enterprise_budget) -> int | None:
    """Cap a user budget by an enterprise upper bound (None = unbounded)."""
    if user_budget is None:
        return enterprise_budget
    if enterprise_budget is None:
        return user_budget
    return min(user_budget, enterprise_budget)


def _swarmflow_allowed_default() -> bool:
    """Default ``swarmflow_allowed`` when no policy was delivered.

    Enterprise deployments fail closed: an undelivered ``team_swarmflow_policy``
    means the management plane never opted the deployment in, so the gate
    denies. Community editions have no management plane at all and keep the
    historical fail-open default.
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    return not is_enterprise()


def _persist_swarmflow_gate_snapshot(session_id: str, swarmflow_config: dict[str, Any]) -> None:
    """Refresh the swarmflow snapshot for sessions whose user never spoke up.

    Two kinds of state, two different write rules:

    * Gate/cap freshness — ``swarmflow_allowed`` / ``swarmflow_budget_cap``
      are refreshed from this turn's resolution on every untouched turn:
      otherwise the snapshot stays at the last expression of intent and,
      after the management plane clears or tightens ``team_swarmflow_policy``,
      untouched sessions keep restoring a stale ``swarmflow_allowed=true``.
    * Intent preservation — ``enable_swarmflow`` / ``swarmflow_budget`` carry
      over from the existing snapshot untouched. Writing resolved values there
      would pin a transient enterprise cap as the user's budget and kill the
      "gate re-opens, old expression revives" contract of the intent tier.
    * Default mirroring — the resolved default lands in a dedicated
      ``swarmflow_default_enabled`` mirror key instead: the web restore path
      mirrors the toggle "on" from it *without* marking the session touched,
      so the mirror follows the management plane every turn and never hardens
      into an explicit expression.
    """
    existing_swarmflow = restore_session_swarmflow_config(session_id) or {}
    persist_session_swarmflow_config(session_id, {
        "enable_swarmflow": coerce_config_bool(
            existing_swarmflow.get("enable_swarmflow", False), False
        ),
        "swarmflow_budget": existing_swarmflow.get("swarmflow_budget"),
        "swarmflow_budget_cap": swarmflow_config.get("swarmflow_budget_cap"),
        "swarmflow_allowed": bool(
            swarmflow_config.get("swarmflow_allowed", _swarmflow_allowed_default())
        ),
        # Mirror = effective-on AND not user-expressed: a carried-over intent
        # (persisted enable=true) must not read as a default mirror.
        "swarmflow_default_enabled": (
            coerce_config_bool(swarmflow_config.get("enable_swarmflow", False), False)
            and not coerce_config_bool(
                swarmflow_config.get("swarmflow_user_enable", False), False
            )
        ),
    })


def _resolve_session_swarmflow_config(
    params: dict | None,
    config_base: dict,
    *,
    session_id: str,
    project_dir: str | None = None,
) -> dict:
    """Resolve session-level swarmflow config.

    Priority for the user/session preference: request params > metadata
    persisted > default (enterprise ``swarmflow.default_enabled``, else
    ``config.yaml`` ``enable_swarmflow``). The enterprise policy is then
    applied on top:

    * ``swarmflow.allowed`` — capability gate; when forbidden the final
      ``enable_swarmflow`` is forced off. When no policy was delivered the
      default is edition-dependent: enterprise deployments deny (undelivered
      ``team_swarmflow_policy`` = never opted in), community editions allow.
      Callers that bypass ``resolve_agent_config`` (auto recovery) must merge
      the enterprise policy into ``config_base`` themselves for the enterprise
      deny-default to resolve against real policy instead of falling through.
    * ``swarmflow.swarmflow_budget`` — upper bound; the effective budget is
      ``min(user, enterprise)``.
    * ``swarmflow.max_workflows`` / ``agents_per_run`` / ``max_agents_total`` —
      carried into ``spec.swarmflow_concurrency`` (engine-level L1/L2/L3);
      keys absent from the policy are absent from the result, so team_manager
      keeps the spec's own limits for them.

    The result carries both the effective values (``enable_swarmflow`` /
    ``swarmflow_budget`` — gate and cap applied) and the user intent
    (``swarmflow_user_enable`` / ``swarmflow_user_budget`` — before the
    policy), so persistence stores what the user chose and the enterprise
    policy keeps being re-read on every resolution.

    ``swarmflow_worktree`` is not a client choice: it follows the project
    directory (selected → isolation armed, absent → withheld), so the
    worktree capability and the work context can never disagree.
    """
    team_cfg = ((config_base.get("modes") or {}).get("team") or {}).get("jiuwen_team") or {}
    policy = team_cfg.get("swarmflow")
    policy = policy if isinstance(policy, dict) else {}
    # Gate default flips by edition: enterprise deployments deny when no
    # policy was delivered (undelivered = never opted in); community editions
    # have no management plane and keep the historical fail-open default.
    allowed = bool(policy.get("allowed", _swarmflow_allowed_default()))
    # Only an explicitly delivered ``default_enabled`` overrides config.yaml;
    # a legacy advanced_config row (no swarmflow columns) leaves it unset.
    default_enabled = (
        bool(policy["default_enabled"]) if "default_enabled" in policy else None
    )
    # Concurrency caps are carried through ONLY when the enterprise policy
    # explicitly provides them: team_manager then keeps the spec's own limits
    # (config.yaml ``swarmflow_concurrency`` assembled by config_loader) as the
    # base instead of silently resetting a deployment-tuned cap to the engine
    # defaults. A cap present but invalid (<= 0) reads as absent.
    max_workflows = _coerce_budget(policy.get("max_workflows"))
    agents_per_run = _coerce_budget(policy.get("agents_per_run"))
    max_agents_total = _coerce_budget(policy.get("max_agents_total"))
    enterprise_budget = _coerce_budget(policy.get("swarmflow_budget"))
    # Clamp engine invariants among the provided caps; team_manager re-clamps
    # the merged result against the spec's base limits. Clamp DOWN to the
    # tighter cap: an enterprise max_agents_total is a hard ceiling (L1 must
    # stay <= L3 for the engine invariant) and is never widened by a
    # co-provided max_workflows.
    if max_agents_total is not None:
        if max_workflows is not None:
            max_workflows = min(max_workflows, max_agents_total)
        if agents_per_run is not None:
            agents_per_run = max(1, min(agents_per_run, max_agents_total))

    config_enabled = coerce_config_bool(team_cfg.get("enable_swarmflow", False), False)
    config_budget = _coerce_budget(team_cfg.get("swarmflow_budget"))
    worktree_flag = bool(str(project_dir or "").strip())

    if params and params.get("enable_swarmflow") is not None:
        enable = coerce_config_bool(params.get("enable_swarmflow"), False)
        budget = _coerce_budget(params.get("swarmflow_budget"))
        source = "request params"
    else:
        persisted = restore_session_swarmflow_config(session_id)
        if persisted is not None:
            enable = coerce_config_bool(persisted.get("enable_swarmflow", False), False)
            budget = _coerce_budget(persisted.get("swarmflow_budget"))
            source = "metadata"
        else:
            enable = default_enabled if default_enabled is not None else config_enabled
            budget = config_budget
            source = "config.yaml"

    # User intent BEFORE enterprise policy: the persisted preference keeps what
    # the user chose, so a later policy change (gate re-opened, cap raised or
    # removed) re-resolves freely instead of staying pinned to the forced
    # values of the round that happened to persist them.
    user_enable = enable
    user_budget = budget
    # Enterprise capability gate: forbidden → force off.
    if not allowed:
        enable = False
    # Enterprise budget upper bound.
    budget = _cap_budget(budget, enterprise_budget)

    result = {
        "enable_swarmflow": enable,
        "swarmflow_user_enable": user_enable,
        "swarmflow_budget": budget,
        "swarmflow_user_budget": user_budget,
        "swarmflow_budget_cap": enterprise_budget,
        "swarmflow_worktree": worktree_flag,
        "swarmflow_allowed": allowed,
    }
    if max_workflows is not None:
        result["swarmflow_max_workflows"] = max_workflows
    if agents_per_run is not None:
        result["swarmflow_agents_per_run"] = agents_per_run
    if max_agents_total is not None:
        result["swarmflow_max_agents_total"] = max_agents_total
    logger.info(
        "[TeamHelpers] swarmflow config (source=%s, session=%s): %s",
        source, session_id, result,
    )
    return result


def _coerce_team_dispatch_mode(value: Any) -> str | None:
    """Return ``value`` as a known dispatch mode, else None."""
    mode = str(value or "").strip().lower()
    return mode if mode in _TEAM_DISPATCH_MODES else None


def persist_session_team_dispatch_mode(session_id: str, dispatch_mode: str) -> None:
    """Persist the session-level team dispatch mode to session metadata.

    Mirrors persist_session_swarmflow_config (read-modify-write, no-op on read
    failure) so a refreshed page restores the mode the team was built with.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        logger.warning(
            "[TeamHelpers] skipping session_team_dispatch_mode persist: "
            "failed to read session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_SESSION_TEAM_DISPATCH_MODE_KEY] = dispatch_mode
    # Synchronous, single-field merge. The queued whole-file write this used to
    # be raced the runtime worker's round-end snapshot: another process could
    # land a whole-file replace between our pre-read and the queue flush, and
    # whichever wrote last erased the other's key. Merging only the owned key
    # under the cross-process write locks keeps both sides' fields alive.
    _enqueue_write(
        session_id,
        metadata,
        sync_write=True,
        merge_fields=frozenset({_SESSION_TEAM_DISPATCH_MODE_KEY}),
    )


def _resolve_session_team_dispatch_mode(
    params: dict | None,
    *,
    session_id: str,
) -> str | None:
    """Resolve the session-level team dispatch mode: params > persisted > unset.

    ``None`` means "not specified" and the team config's ``dispatch_mode``
    stands, so clients that never send the key (TUI, cron) keep the global
    behavior.
    """
    if params is not None:
        requested = _coerce_team_dispatch_mode(params.get("team_dispatch_mode"))
        if requested is not None:
            return requested
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata
    metadata = _read_metadata(session_id, cache_bust=True)
    return _coerce_team_dispatch_mode(metadata.get(_SESSION_TEAM_DISPATCH_MODE_KEY))


def _coerce_team_bootstrap_mode(value: Any) -> str | None:
    """Return ``value`` as a known bootstrap mode, else None."""
    mode = str(value or "").strip().lower()
    return mode if mode in _TEAM_BOOTSTRAP_MODES else None


def persist_session_team_bootstrap_mode(session_id: str, bootstrap_mode: str) -> None:
    """Persist the session-level team bootstrap mode to session metadata.

    Same shape as ``persist_session_team_dispatch_mode``: read-modify-write,
    no-op on read failure, so a refreshed page restores the mode the team was
    built with.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        logger.warning(
            "[TeamHelpers] skipping session_team_bootstrap_mode persist: "
            "failed to read session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_SESSION_TEAM_BOOTSTRAP_MODE_KEY] = bootstrap_mode
    # Same sync single-field merge as persist_session_team_dispatch_mode: the
    # queued whole-file write raced concurrent writers and could erase (or be
    # erased by) their keys.
    _enqueue_write(
        session_id,
        metadata,
        sync_write=True,
        merge_fields=frozenset({_SESSION_TEAM_BOOTSTRAP_MODE_KEY}),
    )


def _resolve_session_team_bootstrap_mode(
    params: dict | None,
    *,
    session_id: str,
) -> str | None:
    """Resolve the session-level team bootstrap mode: params > persisted > unset.

    ``None`` means "not specified" and the team config's ``bootstrap_mode``
    stands, exactly like ``_resolve_session_team_dispatch_mode``.
    """
    if params is not None:
        requested = _coerce_team_bootstrap_mode(params.get("team_bootstrap_mode"))
        if requested is not None:
            return requested
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata
    metadata = _read_metadata(session_id, cache_bust=True)
    return _coerce_team_bootstrap_mode(metadata.get(_SESSION_TEAM_BOOTSTRAP_MODE_KEY))


def _coerce_team_enable_hitt(value: Any) -> bool | None:
    """Return ``value`` when it is a real boolean, else None.

    Truthy strings are not accepted: the switch must be an explicit choice.
    """
    return value if isinstance(value, bool) else None


def persist_session_team_enable_hitt(session_id: str, enable_hitt: bool) -> None:
    """Persist the session-level Human-in-the-Team switch to session metadata.

    Same shape as ``persist_session_team_bootstrap_mode``: synchronous
    single-field merge, no-op on read failure, so a refreshed page and a
    recovered team see the value the team was built with.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        logger.warning(
            "[TeamHelpers] skipping session_team_enable_hitt persist: "
            "failed to read session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_SESSION_TEAM_ENABLE_HITT_KEY] = enable_hitt
    _enqueue_write(
        session_id,
        metadata,
        sync_write=True,
        merge_fields=frozenset({_SESSION_TEAM_ENABLE_HITT_KEY}),
    )


def _resolve_session_team_enable_hitt(
    params: dict | None,
    *,
    session_id: str,
) -> bool | None:
    """Resolve the session-level Human-in-the-Team switch: params > persisted > unset.

    ``None`` means "not specified" and the team config's ``enable_hitt``
    stands, exactly like ``_resolve_session_team_bootstrap_mode``.
    """
    if params is not None:
        requested = _coerce_team_enable_hitt(params.get("team_enable_hitt"))
        if requested is not None:
            return requested
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata
    metadata = _read_metadata(session_id, cache_bust=True)
    return _coerce_team_enable_hitt(metadata.get(_SESSION_TEAM_ENABLE_HITT_KEY))


def _coerce_team_leader_harness(value: Any) -> str | None:
    """Return ``value`` as a known leader harness, else None."""
    from jiuwenswarm.common.team_leader_harness import normalize_leader_harness

    return normalize_leader_harness(value)


def persist_session_team_leader_harness(session_id: str, leader_harness: str) -> None:
    """Persist the session-level leader harness to session metadata.

    Same shape as ``persist_session_team_bootstrap_mode``: synchronous
    single-field merge, no-op on read failure. The stored value is the harness
    the team was built with, so a refreshed page shows it and a cold rebuild
    keeps the leader where it was.
    """
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata, _enqueue_write
    metadata = _read_metadata(session_id, cache_bust=True)
    if not metadata.get("session_id"):
        logger.warning(
            "[TeamHelpers] skipping session_team_leader_harness persist: "
            "failed to read session metadata (session_id=%s)",
            session_id,
        )
        return
    metadata[_SESSION_TEAM_LEADER_HARNESS_KEY] = leader_harness
    _enqueue_write(
        session_id,
        metadata,
        sync_write=True,
        merge_fields=frozenset({_SESSION_TEAM_LEADER_HARNESS_KEY}),
    )


def _resolve_session_team_leader_harness(
    params: dict | None,
    *,
    session_id: str,
) -> str | None:
    """Resolve the session-level leader harness.

    Before the session's team exists: params > persisted > unset. Once the
    team is built (``team_name`` is in metadata) the persisted harness wins:
    the leader keeps the harness it was built with, because a native leader's
    conversation and a third-party leader's thread cannot be carried across.
    A different requested value is logged and ignored; the user starts a new
    conversation to use another harness. ``None`` keeps the team config's
    ``leader.cli_agent``.
    """
    from jiuwenswarm.common.team_leader_harness import normalize_leader_harness
    from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata

    requested = (
        normalize_leader_harness(params.get("team_leader_harness"))
        if params is not None
        else None
    )
    metadata = _read_metadata(session_id, cache_bust=True)
    persisted = normalize_leader_harness(metadata.get(_SESSION_TEAM_LEADER_HARNESS_KEY))
    team_built = bool(str(metadata.get("team_name") or "").strip())
    if team_built and persisted is not None:
        if requested is not None and requested != persisted:
            logger.warning(
                "[TeamHelpers] leader harness is fixed once the team is built; "
                "ignoring requested=%s, keeping=%s (session_id=%s)",
                requested,
                persisted,
                session_id,
            )
        return persisted
    return requested if requested is not None else persisted


def _resolve_team_model_selection(
    params: dict | None,
    *,
    session_id: str,
    restore_stored: bool = True,
) -> dict[str, Any] | None:
    """Resolve the model selection a Team request should carry.

    A request selection wins; a stored Team-binding/session selection fills in
    otherwise. Personal edition restores a cron session's selection against
    the local config catalog so a deleted model falls back to the default.
    Enterprise selections are Gateway template UUIDs that never exist in that
    catalog: restore would misread every one as deleted and silently replace
    it with the unresolvable config placeholder default. Enterprise therefore
    passes selections through untouched — the same convention as the deep
    adapter's enterprise branch — and the spec build resolves them against the
    enterprise config (``team_runtime_config``).
    """
    from agent_gateway.common.model_selection import ModelSelection as SwarmModelSelection
    from jiuwenswarm.enterprise.edition import is_enterprise

    model_selection = params.get("model_selection") if isinstance(params, dict) else None
    if model_selection is not None:
        # Request params are client-controlled, so they carry only the stable
        # business reference; the server resolves and compiles it (a
        # caller-supplied compiled payload with runtime credentials is never
        # accepted).
        model_selection = SwarmModelSelection.model_validate(model_selection).model_dump()
        if (
            not is_enterprise()
            and get_session_metadata(session_id, cache_bust=True).get("cron_id")
        ):
            from jiuwenswarm.server.runtime.model_routing_registry import ModelSelectionResolver

            selected = SwarmModelSelection.model_validate(model_selection)
            model_selection = ModelSelectionResolver().restore(selected).model_dump()
        return model_selection
    if not restore_stored:
        return None
    current_metadata = get_session_metadata(session_id, cache_bust=True)
    stored_selection = None
    team_name_for_selection = str(current_metadata.get("team_name") or "").strip()
    if team_name_for_selection:
        try:
            from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store
            stored_selection = get_team_binding_store().get_team_selection(
                team_name_for_selection
            )
        except Exception:
            stored_selection = None
    if not isinstance(stored_selection, dict):
        from jiuwenswarm.server.runtime.session.model_selection_store import (
            get_session_model_selection,
        )

        try:
            stored = get_session_model_selection(session_id)
        except ValueError:
            stored = None
        stored_selection = (
            stored.model_dump(exclude_none=True) if stored is not None else None
        )
    if isinstance(stored_selection, dict):
        from jiuwenswarm.server.runtime.model_routing_registry import ModelSelectionResolver

        selected = SwarmModelSelection.model_validate(stored_selection)
        # Enterprise selections are absent from the local catalog as well;
        # pass through and let the enterprise-resolved config resolve them.
        model_selection = (
            selected.model_dump()
            if is_enterprise()
            else ModelSelectionResolver().restore(selected).model_dump()
        )
    return model_selection


def _framework_bootstrap_will_build(session_id: str) -> bool:
    """True when a framework bootstrap is about to materialize the Team.

    ``kernel.start()`` builds only while the session has no Team row, and the
    row's ``team_name`` reaches session metadata at ``runtime_ready``. Using
    that fact instead of ``is_first_request`` also covers later requests,
    follow-up fallbacks and cold starts, where the first-request flag is gone
    but the roster would still be materialized.
    """
    try:
        from jiuwenswarm.server.runtime.session.session_metadata import _read_metadata

        metadata = _read_metadata(session_id, cache_bust=True) or {}
    except Exception:  # noqa: BLE001
        logger.debug(
            "[TeamHelpers] framework build metadata read failed: session_id=%s",
            session_id,
            exc_info=True,
        )
        return True
    return not str(metadata.get("team_name") or "").strip()


def _resolve_channel_id(channel_id: str | None) -> str:
    return str(channel_id or "default").strip() or "default"


def _resolve_request_language(request: Any) -> str:
    """Lead-in language for a team send, from the single turn resolver.

    Calls ``_resolved_turn`` so the team check, ``detect`` and the fallback
    language come from one place. An existing session lock keeps the lead-in.
    ``with_language`` replaces only that field, so the envelope set on the
    prepared ``UserTurn`` stays.
    """
    from jiuwenswarm.enterprise.config.preferred_language import (
        configured_preferred_language,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface import _resolved_turn

    return _resolved_turn(request, configured_preferred_language()).language


def _resolve_team_notice_language(request: Any | None = None) -> str:
    """Language for user-facing team quota notices (not turn/session copy)."""
    from jiuwenswarm.enterprise.config.preferred_language import (
        resolve_team_notice_language,
    )

    return resolve_team_notice_language(request)


def _safe_query_preview(query: Any, limit: int = DEFAULT_PREVIEW_MAX_CHARS) -> str:
    return preview_text(query, limit)


# Parsed event types that carry text produced by a model, as opposed to the
# framework control events (team.runtime_ready, tool.use, ...) that also travel
# on the same stream.
_MODEL_OUTPUT_EVENT_TYPES = frozenset({"chat.delta", "chat.final", "chat.reasoning"})

# 前端按 team 分流对话视图时，需要知道这些帧属于哪个 team。见 _tag_team_output_origin。
_TEAM_ATTRIBUTED_EVENT_TYPES = frozenset({
    "chat.delta",
    "chat.final",
    "chat.reasoning",
    "chat.tool_call",
    "chat.tool_result",
    "chat.usage",
    "chat.error",
})


def _resolve_user_turn(
    inputs: dict[str, Any],
    *,
    channel_id: str | None,
    language: str,
) -> UserTurn:
    """Return the turn built by the adapter, or reconstruct a minimal one.

    ``_build_inputs`` attaches the turn for every ``chat.send``; the fallback
    only covers callers that assemble ``inputs`` themselves, and keeps them on
    the same renderer rather than silently delivering a bare string.

    Args:
        inputs: Runner inputs prepared by the adapter.
        channel_id: Channel the request arrived on.
        language: Resolved runtime language.

    Returns:
        The ``UserTurn`` for this request.
    """
    turn = inputs.get(TEAM_PREPARED_TURN_KEY, inputs.get(TEAM_USER_TURN_KEY))
    if isinstance(turn, UserTurn):
        # 团队路径与单 agent 必须用同一回合语言：adapter 预构造的 turn 带的是
        # 入口解析值，这里按调用方重算结果覆盖，避免 lead-in 仍停在 UI 语言。
        return turn.with_language(language) if language else turn
    return UserTurn(
        text=inputs.get("query", ""),
        channel=_resolve_channel_id(channel_id),
        language=language,
        files={},
    )


# 历史渲染过滤锚点：advisory 文本进历史时按此标记剔除（渲染层/摘要层各自过滤）。
_ADVISORY_MARK = ("[swarmflow-advisory]", "[/swarmflow-advisory]")

# advisory 是直接拼进用户正文的，必须跟随回合语言；标记本身不翻译（历史过滤靠它）。
_ADVISORY_TEXT = {
    "zh": {
        "header": "当前有 {count} 个 swarmflow 工作流处于已暂停状态：",
        "script": "脚本",
        "executor": "最近执行者",
        "resume_ticket": '  恢复调用: swarmflow(resume_id="{run_id}", action="resume")',
        "resume_launch": (
            '  恢复调用: swarmflow(resume_id="{run_id}", script_path="{script_path}")'
        ),
        "stop": '  停止调用: swarmflow(resume_id="{run_id}", action="stop")',
        "rules": [
            "处理规则：",
            "1. 用户本条消息已明确要求恢复或停止某个（或全部）工作流时，直接执行对应调用，不要询问；"
            "「继续」这类泛泛表述不算明确要求，走第 2 步。",
            "2. 未明确时，先调用 ask_user 单题：「已暂停的工作流如何处理？」"
            "选项「全部恢复 / 全部停止 / 暂不处理」。「暂不处理」保持暂停，不要自行恢复。",
            "3. 恢复时逐个 run 按最近执行者决定谁来执行：",
            "   - 最近执行者是当前在线的团队成员：你不要自己调用 swarmflow——用 send_message 把该 run 的"
            " run_id 和恢复调用发给该成员（如：你执行的工作流已暂停，请你自己调用"
            ' swarmflow(resume_id="...") 恢复），由它自己恢复。过程叙述与完成结果会注入实际执行恢复的一方，'
            "转交后由该成员自己收到结果并汇报。",
            "   - 最近执行者是你自己，或该成员已不在团队：直接执行该 run 的恢复调用；"
            "完成后结果注入你的对话，由你向用户汇报。",
            "4. 停止时，直接执行对应 run 的停止调用。",
        ],
    },
    "en": {
        "header": "{count} swarmflow workflow(s) are paused:",
        "script": "script",
        "executor": "last executor",
        "resume_ticket": '  resume: swarmflow(resume_id="{run_id}", action="resume")',
        "resume_launch": (
            '  resume: swarmflow(resume_id="{run_id}", script_path="{script_path}")'
        ),
        "stop": '  stop: swarmflow(resume_id="{run_id}", action="stop")',
        "rules": [
            "Handling rules:",
            "1. If this message already names which workflow(s) to resume or stop, execute those calls "
            'directly without asking. A vague "continue" is NOT an explicit request — go to step 2.',
            "2. Otherwise call ask_user with a single question: "
            '"How should the paused workflows be handled?" with options '
            '"Resume all / Stop all / Not now". "Not now" keeps them paused; never resume on your own.',
            "3. When resuming, decide the executor per run from its last executor:",
            "   - Last executor is an online team member: do NOT call swarmflow yourself. Use send_message "
            "to send that member the run_id and the resume call, e.g. tell them their workflow is paused "
            'and they should resume it with swarmflow(resume_id="..."). Narration and completion are '
            "injected into whoever actually resumes it, so after the handoff the member receives the "
            "result and reports it.",
            "   - Last executor is you, or that member has left the team: execute the run's resume call "
            "directly; the result is injected into your conversation and you report it to the user.",
            "4. To stop, execute the run's stop call directly.",
        ],
    },
}


def _should_inject_swarmflow_advisory(
    swarmflow_config: dict[str, Any], query: Any, runs: dict[str, WorkflowRunState],
) -> bool:
    """Whether the leader's turn gets the paused-run advisory prefix.

    Only swarmflow-enabled sessions, only a plain-text query (A2UI /
    InteractiveInput keep their own payload), only when there is something to
    list, and only when the text is addressed to the team — a member-addressed
    message is delivered by the message system, never seen by the leader.
    """
    return bool(
        swarmflow_config.get("enable_swarmflow")
        and isinstance(query, str)
        and runs
        and not _is_member_addressed(query)
    )


def _advisory_runs(team_manager: Any, session_id: str) -> dict[str, WorkflowRunState]:
    """Runs the advisory should list: live handler states, else the snapshot.

    A team pause pops the workflow handler with the runtime, so the next
    chat.send has no handler to ask — but the persisted snapshot still holds
    the paused runs and is the only ledger left until runtime_ready rebuilds
    the handler. Without this fallback the leader gets a bare query and guesses.
    """
    wf_handler = team_manager.get_workflow_handler(session_id)
    if wf_handler is not None:
        return wf_handler.get_run_states()
    return restore_workflow_runs(session_id) or {}


def _inject_swarmflow_context(
    turn: UserTurn,
    runs: dict[str, WorkflowRunState],
    *,
    cold_start: bool,
    controller: Any,
) -> UserTurn:
    """Prepend a resume-advisory prefix to the leader's user turn.

    ``cold_start`` lists every non-terminal run; otherwise only paused runs.
    ``controller`` decides each run's resume plane: a run it still holds a
    pause ticket for resumes in-process (``action="resume"``); any other goes
    through the launch plane (``resume_id + script_path``). Returns ``turn``
    unchanged when there is nothing to inject or the text is not a plain
    string (A2UI / InteractiveInput keep their own payload).

    Handling rules gate every resume through an ask_user popup (skipped only
    when the user's message already names the action) and branch by
    attribution: a run whose executor (the member that last hosted it) is an
    online member is handed back to that member via send_message so the member
    resumes it itself — narration and completion land on whoever executes the
    resume, so the executor stays the executor instead of the leader relaying
    results for it.
    """
    eligible = [
        r for r in runs.values()
        if ((not r.is_terminal) if cold_start else (r.status == "paused"))
    ]
    if not eligible or not isinstance(turn.text, str):
        return turn
    # 这是直接拼进用户正文的说明，必须跟随回合语言；标记保持原样供历史过滤。
    text = _ADVISORY_TEXT["en" if turn.language == "en" else "zh"]
    lines = [
        _ADVISORY_MARK[0],
        text["header"].format(count=len(eligible)),
    ]
    for r in eligible:
        script = r.script_path or r.script or ""
        # The run says who last hosted it so the leader knows whose work it is
        # about to resume; runs without team context stay unannotated,
        # mirroring the frontend badge contract (no badge without executor).
        head = f"- run_id: {r.id}  {text['script']}: {script}"
        if r.executor:
            head += f"  {text['executor']}: {r.executor}"
        lines.append(head)
        # Two resume planes, keyed on the ticket — not on the request shape:
        # a team pause pops the handler so the next chat.send looks like a
        # cold start, yet the controller still holds the ticket in-process and
        # ``action="resume"`` relaunches the cached prefix. Only a run with no
        # ticket (process restart / session switch) needs the launch plane
        # (``resume_id + script_path``, args recovered from the journal).
        # Handing the leader the wrong one makes it bypass the ticket and start
        # a brand-new run instead of resuming.
        if controller.is_paused(r.id):
            lines.append(text["resume_ticket"].format(run_id=r.id))
        elif r.script_path:
            lines.append(
                text["resume_launch"].format(
                    run_id=r.id, script_path=r.script_path
                )
            )
        # stop works on both planes: the tool announces stopped itself when the
        # controller no longer holds the ticket (cold start), no journal seal.
        lines.append(text["stop"].format(run_id=r.id))
    # The tree-view buttons are greyed while the team sleeps, so the leader is
    # the only control path: popup first (only a request that already names
    # the action skips it — a bare「继续」does not), then the run's executor
    # decides who executes the resume. The member that resumes gets the
    # narration and the completion, so handing the resume back to an online
    # executor keeps the run's results with that member instead of the
    # leader collecting and relaying them.
    lines.extend(text["rules"])
    lines.append(_ADVISORY_MARK[1])
    return turn.with_text("\n".join(lines) + "\n\n" + turn.text)


_COLD_START_PRIOR_HISTORY_MAX_MESSAGES = 5
_COLD_START_PRIOR_HISTORY_MAX_CHARS = 8000
_SUBSTANTIVE_AGENT_EVENT_TYPES = frozenset({
    "chat.final",
    "chat.delta",
    "chat.reasoning",
    "chat.tool_call",
    "chat.tool_result",
    "chat.ask_user_question",
    "chat.llm_call_start",
    "chat.llm_call_end",
    "team.task",
})


def _extract_unanswered_prior_user_queries(
    records: list[dict[str, Any]],
    *,
    current_request_id: str,
    current_query: str = "",
) -> list[str]:
    """Return trailing user prompts sent before ``current_request_id`` that never ran.

    When a user cancels/pauses a brand-new Team turn during cold start before
    the Leader ever boots or writes a checkpoint, ``history.jsonl`` already
    contains the user prompt followed only by empty lifecycle records such as
    ``chat.request_completed``. Any substantive assistant/leader output clears
    the pending list so already-answered turns are never replayed.
    """
    cutoff = str(current_request_id or "").strip()
    unanswered: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        rec_rid = str(record.get("request_id") or "").strip()
        if cutoff and rec_rid == cutoff:
            break
        role = str(record.get("role") or "").strip().lower()
        rec_event_type = str(record.get("event_type") or "").strip()
        content = record.get("content")
        text = content.strip() if isinstance(content, str) else ""
        if role == "user":
            if text:
                unanswered.append(text)
            continue
        if rec_event_type in _SUBSTANTIVE_AGENT_EVENT_TYPES or (
            role in {"assistant", "leader", "teammate"} and bool(text)
        ):
            unanswered.clear()
    normalized_current = str(current_query or "").strip()
    while unanswered and normalized_current and unanswered[-1] == normalized_current:
        unanswered.pop()
    if len(unanswered) > _COLD_START_PRIOR_HISTORY_MAX_MESSAGES:
        unanswered = unanswered[-_COLD_START_PRIOR_HISTORY_MAX_MESSAGES:]
    kept: list[str] = []
    total_chars = 0
    for item in reversed(unanswered):
        if total_chars + len(item) > _COLD_START_PRIOR_HISTORY_MAX_CHARS:
            if kept:
                break
            item = item[:_COLD_START_PRIOR_HISTORY_MAX_CHARS]
        kept.append(item)
        total_chars += len(item)
    kept.reverse()
    return kept


async def _load_unanswered_cold_start_user_queries(
    *,
    team_manager: Any,
    session_id: str,
    team_name: str,
    current_request_id: str,
    current_query: str,
) -> list[str]:
    """Load unanswered pre-cutoff user queries only when this Team has no checkpoint yet."""
    from jiuwenswarm.server.runtime.session.session_history import (
        read_session_history_records,
    )

    try:
        records = await asyncio.to_thread(read_session_history_records, session_id)
    except Exception:
        logger.debug(
            "[TeamHelpers] failed reading history for cold-start prior queries: session=%s",
            session_id,
            exc_info=True,
        )
        return []
    prior_queries = _extract_unanswered_prior_user_queries(
        records,
        current_request_id=current_request_id,
        current_query=current_query,
    )
    if not prior_queries:
        return []
    find_paused = getattr(team_manager, "find_paused_runner_team_name", None)
    if callable(find_paused):
        try:
            if await find_paused(session_id):
                return []
        except Exception:
            return []
    try:
        from openjiuwen.agent_teams.runtime.metadata import read_team_namespace

        checkpoint = create_agent_team_session(session_id=session_id)
        await checkpoint.pre_run()
        if read_team_namespace(checkpoint, team_name) is not None:
            return []
    except Exception:
        logger.debug(
            "[TeamHelpers] skipped cold-start prior query recovery (checkpoint check failed): session=%s",
            session_id,
            exc_info=True,
        )
        return []
    return prior_queries


def _should_recover_cold_start_prior_queries(
    *,
    group_input: Any,
    is_bounded_round: bool,
    is_heartbeat_request: bool,
    query: Any,
) -> bool:
    """Return True when a fresh Team cold start is eligible for prior-query recovery."""
    if group_input is not None or is_bounded_round or is_heartbeat_request:
        return False
    if not isinstance(query, str) or not query.strip():
        return False
    return not _is_member_addressed(query)


def _inject_prior_cold_start_user_queries(
    turn: UserTurn,
    prior_queries: list[str],
) -> UserTurn:
    """Prepend earlier unanswered user prompts onto a fresh Team cold-start turn."""
    if not prior_queries or not isinstance(turn.text, str):
        return turn
    if turn.language == "en":
        header = (
            "[Earlier user message(s) in this session were interrupted before "
            "execution started; shown in chronological order for context:]"
        )
        current_label = "[Current user message:]"
    else:
        header = (
            "[以下为本会话中用户先前已发送、但因启动阶段暂停/中断而尚未开始执行的"
            "历史消息，按时间顺序供上下文参考：]"
        )
        current_label = "[当前用户消息：]"
    numbered = "\n".join(f"{idx}. {msg}" for idx, msg in enumerate(prior_queries, 1))
    return turn.with_text(f"{header}\n{numbered}\n\n{current_label}\n{turn.text}")


def _request_trusted_dirs(request: Any) -> list[str]:
    """Return the trusted directories declared by this request.

    Members mount them on their runtime-prompt and permission rails, which is
    how a single agent learns the same list (see ``_apply_runtime_config_stages``).

    Args:
        request: The incoming ``AgentRequest``.

    Returns:
        Non-empty trusted directory paths, or an empty list.
    """
    params = getattr(request, "params", None)
    if not isinstance(params, dict):
        return []
    raw = params.get("trusted_dirs")
    if not isinstance(raw, list):
        return []
    dirs: list[str] = []
    for entry in raw:
        if isinstance(entry, str) and entry.strip():
            dirs.append(entry.strip())
    return dirs


def _is_member_addressed(text: str) -> bool:
    """Whether ``text`` is addressed to specific members rather than the team.

    Mirrors openjiuwen's own split (``TeamAgent._initial_leader_route_payloads``):
    anything that parses to a non-god-view payload — ``@member``, ``$sender``,
    ``@all`` — is delivered by the team's message system instead of becoming
    the leader's user input.

    Args:
        text: User text, possibly starting with routing tokens.

    Returns:
        True when the team message system owns delivery.
    """
    from openjiuwen.agent_teams.interaction.payload import GodViewMessage
    from openjiuwen.agent_teams.interaction.router import parse_interact_str

    payloads = parse_interact_str(text)
    return bool(payloads) and any(not isinstance(p, GodViewMessage) for p in payloads)


def _group_chat_input(request: Any, text: Any) -> dict | None:
    """Convert explicit public input; mention objects carry their core member identity."""
    params = getattr(request, "params", None) or {}
    raw = params.get("query")
    if not isinstance(raw, dict) or raw.get("type") != "group_chat":
        if params.get("type") != "group_chat":
            session_id = getattr(request, "session_id", None)
            if not session_id:
                return None
            metadata = get_session_metadata(session_id, enable_writeback=False) or {}
            if metadata.get("type") != "group_chat":
                return None
            if params.get("type") is not None:
                raise ValueError("a group session requires group_chat input")
        raw = params
    mentions = raw.get("mentions", [])
    if not isinstance(mentions, list):
        raise ValueError("Group mentions must be an array")
    targets = []
    for mention in mentions:
        if isinstance(mention, dict):
            # An expert team is represented by its leader in the outer team.
            mention = mention.get("leader_member_name") or mention.get("member_name")
        if not isinstance(mention, str) or not mention.strip():
            raise ValueError("Each group mention requires a core member name")
        targets.append(mention)
    payload = {
        "type": "group_chat", "body": raw.get("body", text),
        "client_message_id": raw.get("client_message_id") or request.request_id,
        "mentions": list(dict.fromkeys(targets)), "attachments": raw.get("attachments", []),
    }
    if not isinstance(payload["body"], str):
        raise ValueError("Group body must be a string")
    identity = payload["client_message_id"]
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("Group chat requires client_message_id")
    attachments = payload["attachments"]
    if not isinstance(attachments, list):
        raise ValueError("Group attachments must be an array")
    if any(not isinstance(item, dict) for item in attachments):
        raise ValueError("Group attachments must contain JSON objects")
    return payload


def _schedule_group_auto_reply(session_id: str, group_input: dict) -> None:
    """Hand an accepted, unmentioned user message to the group's judge model."""
    try:
        from jiuwenswarm.server.runtime.group_auto_reply import schedule

        schedule(session_id, str(group_input["client_message_id"]))
    except Exception:
        # The message is already archived; a failed judgement must not fail its acceptance.
        logger.warning("[TeamHelpers] group auto reply was not scheduled session_id=%s", session_id, exc_info=True)


async def _record_group_organization_plan(session_id: str, group_input: dict) -> str | None:
    """Record coordination state without changing the message or its mentions."""
    plan = None
    try:
        from jiuwenswarm.agents.swarm.group_route import record_candidate

        plan = await record_candidate(
            session_id,
            mentions=list(group_input["mentions"]),
            body=str(group_input.get("body") or ""),
            plan_id=str(group_input["client_message_id"]),
        )
        logger.info(
            "[TeamHelpers] group organization plan candidate session_id=%s "
            "mentions=%s recorded=%s",
            session_id,
            group_input["mentions"],
            bool(plan),
        )
        if plan is None:
            return None
        return str(plan.get("plan_id") or "") or None
    except asyncio.CancelledError:
        # The caller does not own the plan ID until this coroutine returns.
        # Cover cancellation after persistence but before card publication ends.
        if plan is not None:
            _schedule_unstarted_organization_close(session_id, str(plan.get("plan_id") or ""))
        raise
    except Exception:
        logger.exception(
            "[TeamHelpers] group organization plan failed session_id=%s",
            session_id,
        )
        return None


async def _abandon_unstarted_organization_plan(session_id: str, plan_id: str | None) -> None:
    """Close an early card when this round fails before any proxy turn starts."""
    if not plan_id:
        return
    try:
        from jiuwenswarm.agents.swarm.group_org_bootstrap import fail_unstarted_organization_round

        await fail_unstarted_organization_round(session_id, plan_id)
    except Exception:
        logger.exception(
            "[TeamHelpers] unstarted organization close failed session_id=%s plan_id=%s",
            session_id,
            plan_id,
        )


_organization_close_tasks: set[asyncio.Task] = set()


def _schedule_unstarted_organization_close(session_id: str, plan_id: str | None) -> None:
    """Keep cancellation from dropping the close of a plan that never started."""
    if not plan_id:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_abandon_unstarted_organization_plan(session_id, plan_id))
    _organization_close_tasks.add(task)
    task.add_done_callback(_organization_close_tasks.discard)


def _deliverable(turn: UserTurn, text: Any) -> Any:
    """Render ``text`` into the payload delivered to the team runtime.

    Only messages that become the leader's *user input* get the envelope, which
    is exactly the case a single agent handles — that is what the two modes must
    agree on. Member-addressed messages travel a different channel: the team
    message system wraps them in its own ``<team-inbound from=... type=...>``
    envelope carrying sender, message id, time and reply hint. Rendering the
    user-input envelope inside that one would nest two conflicting headers (the
    inner ``source: web`` / ``type: user input`` contradicting the outer
    ``from``), so those pass through untouched. Attachment paths still reach
    them: the composer inlines the 【上传文档】 block into the message text.

    Args:
        turn: The turn carrying this request's context (files, skills, sender).
        text: User text as it stands after directive / slash / ``$member``
            rewriting.

    Returns:
        The rendered envelope for team-wide input, or ``text`` unchanged when
        the team message system owns delivery.
    """
    if isinstance(text, dict) and text.get("type") == "group_chat":
        return text
    if not isinstance(text, str):
        return turn.with_text(text).render()
    if _is_member_addressed(text):
        return text
    return turn.with_text(text).render()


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


async def _switch_live_team_model(
    team_manager: TeamManager,
    session_id: str,
    team_spec,
) -> str | None:
    """Switch the model of a team that is running when the request chose another one.

    The session model is the model the request selects for the leader. When it
    differs from the model the running team uses, the leader and every member
    that follows that model are moved to the new one without a restart. A
    round that is executing when the request arrives ends first: the model is
    replaced between two rounds.
    A team without a running runtime is left alone: the request builds it on
    the requested model. The message is refused, and the team is left as it
    is, when an agent is waiting for the user's answer, when a background
    workflow is running, when the team cannot be switched in place, and when
    the switch fails with an error.

    Returns:
        The reason the message is refused, or ``None`` when it may go on.
        Nothing is changed when a reason is returned.
    """
    if not await _team_session_has_runtime(team_manager, session_id):
        # Paused or stopped: the request rebuilds the team on the requested model.
        return None
    get_team_agent = getattr(team_manager, "get_team_agent", None)
    leader = get_team_agent(session_id) if callable(get_team_agent) else None
    if leader is None:
        return None
    from openjiuwen.agent_teams.agent.team_agent import (
        agent_model,
        requested_session_model,
        session_model_identity,
    )

    live = session_model_identity(agent_model(leader))
    requested = session_model_identity(requested_session_model(team_spec))
    if live is None or requested is None or live == requested:
        return None

    workflow_handler = team_manager.get_workflow_handler(session_id)
    if workflow_handler is not None and any(
        _run_lamp_active(run) for run in workflow_handler.get_run_states().values()
    ):
        logger.info(
            "[TeamHelpers] model switch refused, a workflow is still running: session_id=%s",
            session_id,
        )
        return "model_switch_busy"

    try:
        result = await Runner.switch_agent_team_model(
            team_name=team_spec.team_name,
            session_id=session_id,
            agent_team=team_spec,
        )
    except Exception:  # noqa: BLE001 - the user is told; the team is left as it is
        logger.exception(
            "[TeamHelpers] model switch failed, the team is left unchanged: session_id=%s",
            session_id,
        )
        return "model_switch_failed"

    logger.info(
        "[TeamHelpers] model switch for live team: session_id=%s result=%s detail=%s",
        session_id,
        getattr(result, "kind", "failed"),
        getattr(result, "detail", ""),
    )
    if result.kind == "switched":
        return None
    if result.kind == "busy":
        return "model_switch_busy"
    if result.kind == "failed" and not await _team_session_has_runtime(team_manager, session_id):
        # The team stopped running while the switch waited for a round, so
        # nothing was switched. The message is delivered like one for a team
        # without a running runtime, which builds the team on the requested model.
        return None
    # The running team cannot be switched in place, for example because a
    # member runs on a third-party runtime. Pausing it lets the next message
    # rebuild the team on the requested model.
    return "model_switch_failed"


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


async def _get_active_team_monitor(
    team_name: str,
    session_id: str,
    *,
    hide_dm: bool = False,
) -> TeamMonitor | None:
    """Resolve a fresh (unstarted) TeamMonitor for the pool's current leader."""
    # create_monitor inside Runner.get_agent_team_monitor freezes the
    # current contextvar session_id into the TeamMonitor (self._session_id).
    # runtime_ready fires before the leader's bind_session, so the
    # contextvar is empty here; bind the explicit session_id so the
    # monitor does not hash an empty session id and target non-existent
    # per-session tables (team_task_<hash> / team_message_<hash>).
    token = set_session_id(session_id)
    try:
        return await Runner.get_agent_team_monitor(
            team_name=team_name,
            session_id=session_id,
            hide_dm=hide_dm,
        )
    finally:
        reset_session_id(token)


def _monitor_handler_is_stale(handler: Any, current_monitor: TeamMonitor | None) -> bool:
    """Return True when ``handler`` listens on a leader the pool no longer holds.

    Core may rebuild a paused runtime inside ``activate`` (``stop_team`` +
    cold recovery, e.g. after the model selection changes) without going
    through swarm teardown.  The old monitor then stays attached to the
    discarded leader: it never receives another event nor an end sentinel, so
    ``is_running`` alone cannot detect it.
    """
    if current_monitor is None or not isinstance(handler, BaseMonitorHandler):
        return False
    bound_agent = handler.bound_team_agent
    current_agent = monitor_team_agent(current_monitor)
    return bound_agent is not None and current_agent is not None and bound_agent is not current_agent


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
    A running handler bound to a leader the runtime pool has since replaced is
    stopped and rebuilt on the current leader.
    """
    tm = get_team_manager(channel_id)

    # --- TeamMonitorHandler ---
    existing_monitor = tm.get_monitor(session_id)
    monitor = await _get_active_team_monitor(team_name, session_id, hide_dm=hide_dm)
    keep_existing = (
        existing_monitor is not None
        and existing_monitor.is_running
        and not _monitor_handler_is_stale(existing_monitor, monitor)
    )
    if existing_monitor is not None and not keep_existing:
        if existing_monitor.is_running:
            logger.info(
                "[TeamHelpers] team leader replaced; rebinding monitor: "
                "channel_id=%s session_id=%s team_name=%s",
                _resolve_channel_id(channel_id),
                session_id,
                team_name,
            )
        # Release the old listener (and its consumer task) before replacing it.
        await existing_monitor.stop()
    if not keep_existing:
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
    wf_monitor = await _get_active_team_monitor(team_name, session_id)
    if existing_wf is not None and existing_wf.is_running:
        if not _monitor_handler_is_stale(existing_wf, wf_monitor):
            return
        logger.info(
            "[TeamHelpers] team leader replaced; rebinding workflow monitor: "
            "channel_id=%s session_id=%s team_name=%s",
            _resolve_channel_id(channel_id),
            session_id,
            team_name,
        )
    if existing_wf is not None:
        # Release the old listener; its in-memory runs are merged below.
        await existing_wf.stop()

    # Build initial_runs: merge in-memory runs from a stopped handler with
    # disk-restored runs. In-memory data is more up-to-date (may contain
    # events not yet persisted), so it takes priority over disk data.
    initial_runs: dict[str, WorkflowRunState] | None = None
    if existing_wf is not None:
        # Stopped handler still holds _runs in memory — prefer these
        initial_runs = existing_wf.get_run_states()
        # Merge disk-restored runs for any IDs not present in memory
        restored_from_disk = _normalize_recovered_runs(
            restore_workflow_runs(session_id), session_id,
        )
        if restored_from_disk:
            for run_id, run_state in restored_from_disk.items():
                if run_id not in initial_runs:
                    initial_runs[run_id] = run_state
        # Clean up the stale handler reference
        tm.pop_workflow_handler(session_id)
    else:
        # No in-memory handler — restore from disk only
        initial_runs = _normalize_recovered_runs(
            restore_workflow_runs(session_id), session_id,
        )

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


def _is_heartbeat_request(request: Any) -> bool:
    metadata = getattr(request, "metadata", None)
    automation = metadata.get("automation") if isinstance(metadata, dict) else None
    if not isinstance(automation, dict):
        params = getattr(request, "params", None)
        automation = params.get("automation") if isinstance(params, dict) else None
    return isinstance(automation, dict) and automation.get("kind") == "heartbeat"


def _is_group_heartbeat_request(request: Any) -> bool:
    """Whether ``request`` is a heartbeat firing inside a group chat session.

    The heartbeat prompt is the leader's own scheduled instruction, not a
    public message: it must reach the leader privately instead of being
    posted into the group conversation as the user.
    """
    if not _is_heartbeat_request(request):
        return False
    session_id = getattr(request, "session_id", None)
    if not session_id:
        return False
    metadata = get_session_metadata(session_id, enable_writeback=False) or {}
    return metadata.get("type") == "group_chat"


async def _drain_cron_delegation_grace_events(
    *,
    request_queue: asyncio.Queue,
    round_state: TeamRoundCompletion,
    grace_seconds: float = 2.0,
) -> list[dict[str, Any]]:
    """Wait briefly after a solo harness final in case task.created events follow."""
    drained: list[dict[str, Any]] = []
    deadline = asyncio.get_running_loop().time() + grace_seconds
    while asyncio.get_running_loop().time() < deadline:
        timeout = max(0.0, deadline - asyncio.get_running_loop().time())
        try:
            event = await asyncio.wait_for(request_queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            break
        if not isinstance(event, dict):
            continue
        drained.append(event)
        round_state.observe(event)
        if round_state.tasks_ever_created:
            break
    return drained


async def _wait_for_bounded_team_round_events(
    *,
    request_queue: asyncio.Queue,
    round_state: TeamRoundCompletion,
    request_id: str,
    channel_id: str | None,
    session_id: str,
    require_terminal: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    """Yield events until one bounded Team round is complete."""
    while True:
        try:
            event = await asyncio.wait_for(request_queue.get(), timeout=0.1)
        except asyncio.TimeoutError:
            if not require_terminal and round_state.can_complete():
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
                        round_state.workflow_completed,
                        round_state.leader_final_seen,
                        round_state.team_round_completed,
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
        if (
            evt_type == "chat.processing_status"
            and event.get("is_processing") is False
            and event.get("is_complete") is True
        ):
            break
        if require_terminal:
            continue
        round_state.observe(event)
        if round_state.can_complete():
            if round_state.should_wait_for_delegation():
                for grace_event in await _drain_cron_delegation_grace_events(
                    request_queue=request_queue,
                    round_state=round_state,
                ):
                    yield grace_event
                if not round_state.can_complete():
                    continue
            logger.info(
                "[TeamHelpers] cron team round complete: channel_id=%s request_id=%s "
                "workflow_completed=%s leader_final_seen=%s team_round_completed=%s "
                "open_tasks=%s active_members=%s",
                _resolve_channel_id(channel_id),
                request_id,
                round_state.workflow_completed,
                round_state.leader_final_seen,
                round_state.team_round_completed,
                len(round_state.open_team_tasks),
                len(round_state.active_team_members),
            )
            break


_CRON_DELEGATION_GRACE_SECONDS = 2.0


async def _finish_cron_team_stream_after_delegation_grace(
    channel_id: str | None,
    session_id: str,
    round_id: Any,
    expected_completion: dict[str, Any] | None = None,
) -> None:
    """Wait briefly after a solo harness final before ending the cron team stream."""
    await asyncio.sleep(_CRON_DELEGATION_GRACE_SECONDS)
    resolved_channel_id = _resolve_channel_id(channel_id)
    completion = get_team_manager(channel_id).get_cron_completion(session_id)
    if completion is None or (expected_completion is not None and completion is not expected_completion):
        return
    facts: TeamRoundCompletion = completion["facts"]
    if facts.tasks_ever_created:
        completion["finish_scheduled"] = False
        return
    if not facts.can_complete():
        completion["finish_scheduled"] = False
        return
    await _finish_cron_team_stream_after_round(channel_id, session_id, round_id, completion)


async def _finish_cron_team_stream_after_round(
    channel_id: str | None,
    session_id: str,
    round_id: Any,
    expected_completion: dict[str, Any] | None = None,
) -> None:
    """Cancel the background team stream once cron SwarmFlow + leader report are done."""
    resolved_channel_id = _resolve_channel_id(channel_id)
    team_manager = get_team_manager(channel_id)
    try:
        completion = expected_completion or team_manager.get_cron_completion(session_id)
        if completion is None:
            return
        await team_manager.finish_cron_stream(session_id, completion, round_id)
        logger.info(
            "[TeamHelpers] cron team stream finished early: source=cron_round_finished "
            "is_processing=False channel_id=%s session_id=%s round_id=%s",
            resolved_channel_id,
            session_id,
            round_id,
        )
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] cron team stream finish failed: channel_id=%s session_id=%s error=%s",
            resolved_channel_id,
            session_id,
            exc,
        )


def _release_cron_waiter_completion(team_manager: Any, session_id: str, request_id: str) -> None:
    """Leave a scheduled finisher's ownership fence intact after its waiter exits."""
    completion = team_manager.get_cron_completion(session_id)
    if (
        completion is not None and completion.get("request_id") == request_id
        and not completion.get("finish_scheduled")
    ):
        team_manager.pop_cron_completion(session_id)


def _try_finish_cron_team_stream(
    channel_id: str | None,
    session_id: str,
    event: dict[str, Any],
) -> None:
    """End persistent team streams for cron once workflow completes and leader reports."""
    team_manager = get_team_manager(channel_id)
    waiters = team_manager.get_waiters(session_id)
    cron_request_id = next((rid for rid, _ in waiters if _is_cron_request_id(rid)), None)
    if cron_request_id is None:
        return

    completion = team_manager.setdefault_cron_completion(
        session_id,
        {
            "facts": TeamRoundCompletion(),
            **team_manager.cron_completion_owner(session_id, cron_request_id),
            "channel_id": _resolve_channel_id(channel_id),
            "round_id": None,
            "finish_scheduled": False,
        },
    )
    facts: TeamRoundCompletion = completion["facts"]
    facts.observe(event)
    if isinstance(event, dict) and str(event.get("event_type") or "").strip() == "chat.final":
        completion["round_id"] = event.get("rid")

    if facts.can_complete() and not completion.get("finish_scheduled"):
        completion["finish_scheduled"] = True
        round_id = completion.get("round_id")
        if facts.should_wait_for_delegation():
            asyncio.create_task(
                _finish_cron_team_stream_after_delegation_grace(
                    channel_id,
                    session_id,
                    round_id,
                    completion,
                ),
                name=f"cron-team-grace-{session_id}",
            )
            return
        asyncio.create_task(
            _finish_cron_team_stream_after_round(
                channel_id,
                session_id,
                round_id,
                completion,
            ),
            name=f"cron-team-finish-{session_id}",
        )


async def _broadcast_event(
    channel_id: str | None, session_id: str, event: dict[str, Any]
) -> bool:
    """Broadcast an event and report whether any waiter received it.

    Returns:
        True when at least one waiter queue received the event.  The answer
        comes from ``TeamManager.broadcast_event`` itself, so the delivery
        decision is atomic with the broadcast.
    """
    tm = get_team_manager(channel_id)
    if event and event.get("event_type") == 'team.error':
        event.update({"event_type": "chat.error"})
    result = tm.broadcast_event(session_id, event, channel_id=channel_id)
    if inspect.isawaitable(result):
        result = await result
    _try_finish_cron_team_stream(channel_id, session_id, event)
    return bool(result)


def _approval_chunk_from_event(evt: Any) -> dict[str, Any] | None:
    if stream_chunk_writes_history(evt):
        return None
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


async def _broadcast_cold_recovered_task_freeze(
    channel_id: str | None,
    session_id: str,
    team_name: str,
) -> None:
    """Persist presentation for tasks whose former in-memory execution is gone.

    Runtime-ready precedes the new leader's stream. A cold activation can read
    the old board, but neither that board nor a new user message owns its tasks.
    Real task transitions subsequently unfreeze individual rows.
    """
    try:
        monitor = get_team_manager(channel_id).get_monitor_handler(session_id)
        if monitor is None or monitor.team_id != team_name:
            return
        snapshot = await monitor.get_team_snapshot()
        if not isinstance(snapshot, dict):
            return
        for task in snapshot.get("tasks", []):
            if not isinstance(task, dict) or not task.get("task_id"):
                continue
            if task.get("status") not in {"planning", "in_progress", "in_review"}:
                continue
            event = _team_event_envelope("team.task", session_id, {
                **task,
                "type": "team.task.interrupted",
                "team_id": team_name,
                "progress_frozen": True,
                "progress_frozen_reason": "runtime_unavailable",
            })
            await run_history_io(_persist_team_history_event, channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)
    except Exception:
        logger.warning(
            "[TeamHelpers] cold recovered task freeze failed: session_id=%s team_name=%s",
            session_id, team_name, exc_info=True,
        )


# Execution statuses the convergence backstop replays. The close-up paths that
# trigger the replay (team.idle / team.completed) only fire after the core
# settle finished the full convergence chain (COMPLETING -> COMPLETED -> IDLE),
# so the persisted value is idle by construction; anything else (members still
# running, failure rows) must not be replayed — failure statuses are consumed
# by the group execution layer and would misreport an active execution.
_EXECUTION_BACKSTOP_STATUSES = frozenset({ExecutionStatus.IDLE.value})


async def _broadcast_member_execution_snapshot(
    channel_id: str | None,
    session_id: str,
    team_id: str,
) -> None:
    """Emit one execution_changed frame per member from the persisted state.

    The round terminal can be delivered before the per-member
    execution_changed convergence frames reach consumers (issue #7297);
    this close-up reads the authoritative execution statuses
    from the team database — including the leader, which the frontend roster
    snapshot deliberately excludes — and emits one idempotent
    ``team.member.execution_changed`` frame per member so consumers tracking
    the migration sequence end on the converged state. Frames carry only
    ``new_status``: no reliable "old" exists once a transition was lost.
    Only the converged idle value is replayed; anything else (members still
    running, failure rows) is not, so a stale failure value can never be
    mistaken for a fresh transition.
    Best-effort; a failure here must not block the surrounding snapshot,
    and one member's failed frame must not drop the rest of the roster.
    """
    if not team_id:
        return
    try:
        members = await TeamMonitorHandler.get_member_list_from_db(team_id)
        if not members:
            return
        for member in members:
            member_id = str(member.get("member_id") or "").strip()
            execution = str(member.get("execution_status") or "").strip()
            if not member_id or execution not in _EXECUTION_BACKSTOP_STATUSES:
                continue
            event = _team_event_envelope(
                "team.member",
                session_id,
                {
                    "type": "team.member.execution_changed",
                    "team_id": team_id,
                    "member_id": member_id,
                    "new_status": execution,
                },
            )
            # The two delivery channels fail independently: a history write
            # failure must not skip the live broadcast (the wire frame is what
            # consumers track for convergence), and neither may drop the rest
            # of the roster. The paused-member companion in
            # team_session_lifecycle follows the same split.
            try:
                await run_history_io(_persist_team_history_event, channel_id, session_id, event)
            except Exception:
                logger.warning(
                    "[TeamHelpers] member execution snapshot record failed: "
                    "session_id=%s member_id=%s",
                    session_id,
                    member_id,
                    exc_info=True,
                )
            try:
                await _broadcast_event(channel_id, session_id, event)
            except Exception:
                logger.warning(
                    "[TeamHelpers] member execution snapshot broadcast failed: "
                    "session_id=%s member_id=%s",
                    session_id,
                    member_id,
                    exc_info=True,
                )
    except Exception:
        logger.warning(
            "[TeamHelpers] member execution snapshot failed: session_id=%s team_id=%s",
            session_id,
            team_id,
            exc_info=True,
        )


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
            await run_history_io(_persist_team_history_event, channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)

        # Execution convergence backstop (#7297): the round terminal can be
        # delivered before the per-member execution_changed convergence
        # frames, so consumers tracking the migration sequence would end on
        # a stale running state. The database is the authority — the roster above
        # deliberately excludes the leader for the frontend panel, so query
        # the full member list (leader included) and emit one idempotent
        # frame per member carrying the persisted execution status. Same
        # persist+broadcast path as the status snapshot above; mirrors the
        # paused-member (#6927) and cold-recovered task (#6795) backstops.
        await _broadcast_member_execution_snapshot(channel_id, session_id, team_id)

        # Replay mirrored workflow members from the checkpointed run states so
        # a full page refresh restores them grouped by ``workflow_run_id`` —
        # including members of already-finished runs, whose live events will
        # never come again. Mirrored members have no DB row, so the DB snapshot
        # cannot cover them; DB members stay authoritative, so a run member
        # sharing a DB member_id is skipped.
        get_wf_handler = getattr(team_manager, "get_workflow_handler", None)
        if get_wf_handler is not None:
            wf_handler = get_wf_handler(session_id)
            if wf_handler is not None:
                # Departed members keep their DB row too, so their ids stay
                # reserved even though they are off the roster.
                db_member_ids = {
                    m.get("member_id", "")
                    for m in (*snapshot.get("members", []), *snapshot.get("departed_members", []))
                }
                # Iterative loops reuse an agent id across phases of one run;
                # like the live path's session-wide spawned_members, each
                # mirrored member is emitted exactly once per replay.
                replayed_member_ids: set[str] = set()
                for run in getattr(wf_handler, "get_run_states", lambda: {})().values():
                    if not run.id:
                        continue
                    for phase in run.phases:
                        for agent in phase.agents:
                            member_id = f"{run.id}:{agent.id}"
                            if member_id in db_member_ids or member_id in replayed_member_ids:
                                continue
                            replayed_member_ids.add(member_id)
                            event = _team_event_envelope(
                                "team.member",
                                session_id,
                                _wf_spawned_member_event(
                                    run.id,
                                    team_id,
                                    agent.model_dump(exclude_none=True),
                                    status=_wf_agent_status_to_member_status(agent.status),
                                ),
                            )
                            await run_history_io(
                                _persist_team_history_event, channel_id, session_id, event
                            )
                            await _broadcast_event(channel_id, session_id, event)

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
            await run_history_io(_persist_team_history_event, channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)
    except Exception:
        logger.debug(
            "[TeamHelpers] failed to broadcast team state snapshot: session_id=%s",
            session_id,
        )


# Leader tools that add rows to the team roster. They only persist the member
# (status ``unstarted``); the framework publishes ``member_spawned`` when a
# member is actually started, which normally happens much later, when a message
# addressed to it wakes it up. Clients would have no roster until then.
_ROSTER_MUTATING_TOOLS = frozenset({
    "build_team",
    "spawn_teammate",
    "spawn_human_agent",
    "spawn_bridge_agent",
    "spawn_expert",
})


def _bare_tool_name(tool_name: str) -> str:
    """Strip the MCP namespace a third-party harness shows a team tool under.

    A leader on Claude Code calls ``spawn_teammate`` as
    ``mcp__<server>__spawn_teammate`` and one on Codex as
    ``mcp__<server>.spawn_teammate``; a native leader uses the bare name.
    """
    if not tool_name.startswith("mcp__"):
        return tool_name
    return tool_name.rsplit("__", 1)[-1].rsplit(".", 1)[-1]


async def _read_team_roster(
    channel_id: str | None,
    session_id: str,
    team_name: str,
) -> list[dict[str, Any]]:
    """Read the team's members, leader excluded.

    Prefers the live monitor, which already drops the leader. Falls back to the
    database when the monitor is not up yet — the roster tools write their rows
    before ``team.runtime_ready`` on a freshly built team, so the fallback is
    the normal path for the very first ``build_team``, not an edge case.

    Args:
        channel_id: Channel the session belongs to.
        session_id: Session whose team is read.
        team_name: Team to read from the database in the fallback path.

    Returns:
        Member dicts shaped like ``TeamMonitorHandler.get_member_list``; empty
        when neither source can answer.
    """
    monitor_handler = get_team_manager(channel_id).get_monitor_handler(session_id)
    if monitor_handler is not None:
        members = await monitor_handler.get_member_list()
        if members:
            return members
    if not team_name:
        return []
    return await TeamMonitorHandler.get_member_list_from_db(
        team_name,
        exclude_leader=True,
    ) or []


async def _announce_team_roster(
    channel_id: str | None,
    session_id: str,
    team_name: str,
    announced_members: set[str],
) -> None:
    """Tell clients about roster members they have not been told about yet.

    A member exists from the moment the leader creates it, but nothing on the
    event bus says so until it is started. That leaves the frontend without a
    member list, so the user cannot ``@`` anyone — and ``@`` is exactly what
    starts a member (the runtime auto-starts the addressed member before
    delivering to it). This closes that loop by announcing created-but-unstarted
    members, carrying their real status so clients render them as such.

    Args:
        channel_id: Channel the session belongs to.
        session_id: Session whose roster is announced.
        team_name: Team name used when falling back to the database.
        announced_members: Member names already announced on this stream;
            updated in place so each member is announced exactly once.
    """
    try:
        members = await _read_team_roster(channel_id, session_id, team_name)
        fresh: list[dict[str, Any]] = []
        for member in members:
            candidate_id = str(member.get("member_id") or "").strip()
            if is_departed_member(member.get("status")):
                continue
            if not candidate_id or candidate_id in announced_members:
                continue
            fresh.append(member)
        if not fresh:
            return
        for member in fresh:
            member_id = str(member["member_id"]).strip()
            announced_members.add(member_id)
            role = str(member.get("role") or "")
            event = {
                "event_type": "team.member",
                "session_id": session_id,
                "event": {
                    "type": "team.member.registered",
                    "team_id": team_name,
                    "member_id": member_id,
                    "name": member.get("name"),
                    "status": member.get("status"),
                    "execution_status": member.get("execution_status"),
                    # Same convention as the monitor's spawned event: clients
                    # read ``mode`` to tell a human avatar from an AI member.
                    "mode": "human" if role == TeamRole.HUMAN_AGENT.value else role,
                    "role": role,
                    # An external CLI member's role is a plain teammate; only
                    # this says which CLI backs it (claude / codex).
                    "cli_agent": member.get("cli_agent"),
                },
            }
            await run_history_io(_persist_team_history_event, channel_id, session_id, event)
            await _broadcast_event(channel_id, session_id, event)
        logger.info(
            "[TeamHelpers] announced team roster: channel_id=%s session_id=%s members=%s",
            _resolve_channel_id(channel_id),
            session_id,
            [m["member_id"] for m in fresh],
        )
    except Exception as exc:
        logger.warning(
            "[TeamHelpers] failed to announce team roster: session_id=%s error=%s",
            session_id,
            exc,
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
    # team.runtime_ready / team.completed / team.idle are leader-level control
    # events that carry no per-member content but must be forwarded to the
    # frontend.
    if chunk_type == "message" and isinstance(payload, dict):
        event_type_str = payload.get("event_type")
        if event_type_str in ("team.runtime_ready", "team.completed", "team.idle"):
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


def _enrich_teammate_event(parsed: dict[str, Any], chunk: Any) -> dict[str, Any]:
    """Enrich a parsed teammate event with role and source_member for frontend display."""
    parsed["role"] = TeamRole.TEAMMATE.value
    # TeamOutputSchema uses source_member (not member_name) for the member identifier
    source_member = getattr(chunk, "source_member", None)
    if source_member:
        parsed["member_name"] = str(source_member)
    return parsed


_TEAM_TOOL_RESULT_TEXT_LIMIT = 512


def _tag_team_output_origin(parsed: dict[str, Any], team_name: str) -> dict[str, Any]:
    """给模型产出的帧打上 team_name/team_id，供前端分流到各自的对话视图。

    一个 session 可以同时挂多个 team（TeamRuntimePool 以 team_name 为键、按
    current_session_id 归属），而 chat.delta / chat.reasoning 这些帧本身不带任何
    team 标识——前端只有一个 session_id 可用于归属，于是多个 team 的流会混进同一份
    messages 里，切换 team 时看到的是同一段对话。

    只标注模型产出与工具事件：team.member / team.task / team.completed 这类控制帧
    的归属由 payload 内层的 team_id 表达，重复注入外层 team_name 反而会让既有的
    fan_out / agent_ref 推导（_build_team_event_chunk_meta 读 event.event 内层）
    与外层字段不一致。
    """
    if not team_name:
        return parsed
    if parsed.get("event_type") not in _TEAM_ATTRIBUTED_EVENT_TYPES:
        return parsed
    parsed["team_name"] = team_name
    parsed["team_id"] = team_name
    return parsed


async def _current_pool_team_agent(team_name: str) -> Any | None:
    """Return the TeamAgent currently owned by Runner for ``team_name``."""
    try:
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        from jiuwenswarm.agents.harness.team.team_manager import (
            _runner_team_runtime_manager,
        )

        runtime = _runner_team_runtime_manager(GLOBAL_RUNNER)
        entry = await runtime.pool.get(team_name)
        return getattr(entry, "agent", None) if entry is not None else None
    except Exception:
        logger.debug(
            "[TeamHelpers] resolve pool team agent failed: team_name=%s",
            team_name,
            exc_info=True,
        )
        return None


def _record_session_team_occupancy(
    *,
    request: Any | None,
    session_id: str,
    runtime_team_name: str,
) -> None:
    """Count a chat-created team against the user's team quota.

    ``team.create`` already reserves a lease. A team that becomes ready from
    the chat path only writes ``team_name`` onto the session, so the user's
    used count would stay 0 while the team exists.
    """
    if request is None or not str(runtime_team_name or "").strip():
        return
    try:
        from jiuwenswarm.enterprise.team.handlers import (
            ensure_session_team_occupancy,
            request_identity,
        )
        from jiuwenswarm.enterprise.team.quota import TeamQuotaExceeded

        if not request_identity(request).user_id:
            return
        metadata = get_session_metadata(session_id)
        template_id = str(metadata.get("team_template_id") or "").strip()
        ensure_session_team_occupancy(
            request,
            session_id=session_id,
            team_name=str(runtime_team_name).strip(),
            template_id=template_id,
        )
    except TeamQuotaExceeded:
        logger.warning(
            "[TeamHelpers] session team exceeds quota: session_id=%s team_name=%s",
            session_id,
            runtime_team_name,
        )
    except Exception:  # noqa: BLE001
        logger.debug("[TeamHelpers] session team occupancy record failed", exc_info=True)


def _enterprise_prereserve_team_slot(
    request: Any,
    session_id: str,
) -> tuple[str | None, Any]:
    """Reserve one team slot before an enterprise chat creates a team.

    Returns ``(user_message, lease)``. A message means the create must stop.
    Personal edition never calls this. An existing session entity is left alone.
    """
    from jiuwenswarm.enterprise.team.handlers import request_identity
    from jiuwenswarm.enterprise.team.quota import (
        TeamQuotaExceeded,
        get_team_quota_service,
        team_quota_user_message,
    )

    identity = request_identity(request)
    if not identity.user_id:
        return None, None
    try:
        # Entity lookup and the reservation are one MySQL call.
        lease = get_team_quota_service().reserve_team_create(
            identity,
            session_id,
            on_existing="skip",
        )
    except TeamQuotaExceeded as exc:
        return (
            team_quota_user_message(
                exc, language=_resolve_team_notice_language(request)
            ),
            None,
        )
    if getattr(lease, "noop", False):
        return None, None
    return None, lease


def _release_uncommitted_team_create(lease: Any) -> None:
    """Return a chat-path reservation that never became a committed team."""
    if lease is None or getattr(lease, "noop", False):
        return
    key = str(getattr(lease, "idempotency_key", "") or "")
    prefix = "session:"
    if not key.startswith(prefix):
        return
    from jiuwenswarm.enterprise.team.quota import (
        STATUS_RESERVED,
        get_team_quota_service,
    )

    from jiuwenswarm.infrastructure.db.team_store_actor import use_shared_team_store

    quota = get_team_quota_service()
    if use_shared_team_store():
        quota.release_reserved_create(key[len(prefix):])
        return
    row = quota.peek_team_create_lease(key[len(prefix):])
    if row is None or row.get("status") != STATUS_RESERVED:
        return
    quota.release_lease(lease)


async def _release_team_create_off_loop(lease: Any) -> None:
    """Release a chat reservation without blocking the HTTP event loop."""
    from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

    await run_team_store(_release_uncommitted_team_create, lease)


def _release_uncommitted_session_team_create(session_id: str) -> None:
    """Release a chat reservation that is still reserved when its stream ends."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return
    from jiuwenswarm.enterprise.team.quota import get_team_quota_service

    get_team_quota_service().release_reserved_create(sid)


async def _release_stream_team_create(session_id: str) -> None:
    from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

    await run_team_store(_release_uncommitted_session_team_create, session_id)


def _hold_uncommitted_team_create(session_id: str) -> None:
    """Keep a still-reserved chat lease occupying while its stream is alive."""
    sid = str(session_id or "").strip()
    if not sid:
        return
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not is_enterprise():
        return
    from jiuwenswarm.enterprise.team.quota import get_team_quota_service

    get_team_quota_service().hold_reserved_create(sid)


async def _hold_team_create_off_loop(session_id: str) -> None:
    from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

    await run_team_store(_hold_uncommitted_team_create, session_id)


async def _refresh_team_create_hold(session_id: str) -> None:
    """Refresh a held team-create reservation until this stream task ends.

    The first wait is the full interval. A committed lease matches no row.
    """
    from jiuwenswarm.enterprise.team.quota import HOLD_REFRESH_INTERVAL_SEC

    while True:
        await asyncio.sleep(HOLD_REFRESH_INTERVAL_SEC)
        try:
            await _hold_team_create_off_loop(session_id)
        except Exception:
            logger.debug(
                "[TeamHelpers] team-create hold refresh failed: session_id=%s",
                session_id,
                exc_info=True,
            )


async def _apply_enterprise_runtime_ready_hooks(
    *,
    channel_id: str | None,
    session_id: str,
    runtime_team_name: str,
    parsed: dict[str, Any],
    request: Any | None = None,
) -> None:
    """Attach the teammate quota guard and back-fill team identity on ready."""
    from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

    team_agent = await _current_pool_team_agent(runtime_team_name)
    backend = getattr(team_agent, "team_backend", None)
    if getattr(backend, "conversation_mode", None) == "group_chat":
        from jiuwenswarm.enterprise.team.member_limits import detach_teammate_limit_guard

        detach_teammate_limit_guard(team_agent)
        return

    await run_team_store(
        _record_session_team_occupancy,
        request=request,
        session_id=session_id,
        runtime_team_name=runtime_team_name,
    )
    try:
        from jiuwenswarm.enterprise.team.member_limits import attach_teammate_limit_guard, quota_member_names

        if team_agent is not None:
            team_id = ""
            owner = None
            try:
                from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store
                from jiuwenswarm.enterprise.team.control_store import get_team_control_store

                def _entity_for_session() -> Any:
                    return get_team_control_store().get_entity_by_session(session_id)

                entity = await run_team_store(_entity_for_session)
                if entity is not None:
                    team_id = entity.team_id
                    owner = entity.owner
            except Exception:  # noqa: BLE001
                team_id = ""
            max_teammates = 0
            from jiuwenswarm.enterprise.edition import is_enterprise

            # Personal edition keeps its historical guard behavior. The owner
            # fallback and platform member cap are enterprise-only.
            if is_enterprise():
                try:
                    from jiuwenswarm.enterprise.team.control_store import OwnerIdentity
                    from jiuwenswarm.enterprise.team.handlers import request_identity
                    from jiuwenswarm.enterprise.team.quota import get_team_quota_service

                    if owner is None and request is not None:
                        candidate = request_identity(request)
                        if str(getattr(candidate, "user_id", "") or "").strip():
                            owner = candidate
                    # Routed/restored sessions may have no request contextvar or
                    # control entity at runtime_ready. Fall back to the session
                    # metadata identity so the member cap is still resolved
                    # instead of silently skipping the guard.
                    if owner is None or not str(getattr(owner, "user_id", "") or "").strip():
                        metadata = get_session_metadata(session_id) or {}
                        channel_metadata = metadata.get("channel_metadata") or {}
                        routing = (
                            channel_metadata.get("routing")
                            if isinstance(channel_metadata, dict)
                            else {}
                        ) or {}
                        candidate = OwnerIdentity(
                            user_id=str(metadata.get("user_id") or "").strip(),
                            group_id=str(routing.get("group_id") or "").strip(),
                            bot_id=str(routing.get("bot_id") or "").strip(),
                        )
                        if candidate.user_id:
                            owner = candidate
                    if owner is not None and str(getattr(owner, "user_id", "") or "").strip():
                        limits = await run_team_store(
                            get_team_quota_service().resolve_limits,
                            owner,
                        )
                        max_teammates = int(limits.max_teammates_per_team)
                except Exception:  # noqa: BLE001
                    logger.debug("[TeamHelpers] teammate limit resolve failed", exc_info=True)
                if max_teammates <= 0:
                    # Enterprise quota always has a platform default. If the
                    # owner is unresolved (and the team has no control entity),
                    # leaving max_teammates=0 would skip the guard entirely and
                    # let a bulk AgentGroup/Skill roster exceed the cap. Fail
                    # closed only while the quota feature itself is enabled.
                    from jiuwenswarm.enterprise.team.member_limits import (
                        DEFAULT_MAX_TEAMMATES,
                    )
                    from jiuwenswarm.enterprise.team.quota import team_quota_enabled

                    if team_quota_enabled():
                        max_teammates = DEFAULT_MAX_TEAMMATES
                        logger.warning(
                            "[TeamHelpers] member cap unresolved; using default=%s "
                            "session_id=%s team_name=%s",
                            max_teammates,
                            session_id,
                            runtime_team_name,
                        )
            # Resolve notice language when the quota fires, from the current
            # stream request (ui_language → preference). Do not capture the
            # runtime_ready language: the same Team backend keeps the guard
            # (_GUARD_ATTR short-circuits re-attach) and a later chat.send may
            # switch UI language. Do not use resolve_preferred_language(): the
            # turn memo is query/session lock.
            attach_teammate_limit_guard(
                team_agent,
                max_teammates=max_teammates,
                team_id=team_id,
                owner=owner,
                on_quota_exceeded=lambda **kwargs: _emit_teammate_quota_notice(
                    channel_id,
                    session_id,
                    language=_resolve_team_notice_language(
                        _TEAM_STREAM_REQUEST.get()
                    ),
                    **kwargs,
                ),
            )
            # Swarmflow workers are created outside TeamBackend.spawn_member,
            # so register the same whole-team cap for that execution path too.
            # Design canvas nodes are a separate execution surface, not the
            # user-facing team roster, so leave team.design alone.
            mode = ""
            params = getattr(request, "params", None) if request is not None else None
            if isinstance(params, dict):
                mode = str(params.get("mode") or "").strip()
            if not mode:
                try:
                    mode = str(get_session_metadata(session_id).get("mode") or "").strip()
                except Exception:  # noqa: BLE001
                    mode = ""
            if is_enterprise() and max_teammates > 0 and mode != NEW_TEAM_DESIGN:
                from jiuwenswarm.enterprise.team.member_limits import (
                    install_swarmflow_worker_quota_guard,
                    register_swarmflow_worker_quota,
                )

                register_swarmflow_worker_quota(
                    session_id=session_id,
                    team_name=runtime_team_name,
                    max_teammates=max_teammates,
                    on_quota_exceeded=lambda **kwargs: _emit_teammate_quota_notice(
                        channel_id,
                        session_id,
                        language=_resolve_team_notice_language(
                            _TEAM_STREAM_REQUEST.get()
                        ),
                        **kwargs,
                    ),
                )
                install_swarmflow_worker_quota_guard()
            if team_id:
                try:
                    from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store
                    from jiuwenswarm.enterprise.team.quota import get_team_quota_service

                    backend = getattr(team_agent, "team_backend", None)
                    leader_name = str(getattr(backend, "leader_member_name", "") or "")
                    names: list[str] = []
                    if backend is not None and getattr(backend, "db", None) is not None:
                        names = [name for name in await quota_member_names(backend) if name != leader_name]
                    await run_team_store(
                        get_team_quota_service().reconcile_local_roster,
                        team_id,
                        names,
                    )
                except Exception:  # noqa: BLE001
                    logger.debug("[TeamHelpers] teammate quota roster reconcile failed", exc_info=True)
        else:
            logger.warning(
                "[TeamHelpers] teammate quota guard not attached: no pooled leader agent "
                "session_id=%s team_name=%s",
                session_id,
                runtime_team_name,
            )
    except Exception:  # noqa: BLE001
        logger.debug("[TeamHelpers] teammate limit guard attach failed", exc_info=True)

    try:
        from jiuwenswarm.enterprise.team.membership import materialize_pending_memberships

        await materialize_pending_memberships(
            runtime_team_name=runtime_team_name,
            session_id=session_id,
            channel_id=channel_id,
        )
    except Exception:  # noqa: BLE001
        logger.debug("[TeamHelpers] materialize pending memberships failed", exc_info=True)

    try:
        from jiuwenswarm.enterprise.team.control_bridge import entity_payload
        from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

        entity = await run_team_store(
            entity_payload,
            session_id=session_id,
            team_name=runtime_team_name,
        )
        if entity:
            parsed.setdefault("team_id", entity.get("team_id"))
            parsed.setdefault(
                "owner",
                {
                    "user_id": entity.get("owner_user_id", ""),
                    "group_id": entity.get("owner_group_id", ""),
                    "bot_id": entity.get("owner_bot_id", ""),
                },
            )
            parsed.setdefault("team_status", entity.get("status"))
    except Exception:  # noqa: BLE001
        logger.debug("[TeamHelpers] runtime_ready entity enrich failed", exc_info=True)


def _emit_teammate_quota_notice(
    channel_id: str | None,
    session_id: str,
    *,
    used: int,
    limit: int,
    member_name: str = "",
    language: str | None = None,
    **_kwargs: Any,
) -> None:
    """Show one user-facing teammate-quota notice per round."""
    from jiuwenswarm.enterprise.team.member_limits import teammate_quota_user_message

    tm = get_team_manager(channel_id)
    claim = getattr(tm, "claim_teammate_quota_notice", None)
    if callable(claim) and not claim(session_id):
        return
    content = teammate_quota_user_message(limit, language=language)
    event = {
        "event_type": "chat.notice",
        "notice_type": "team_teammate_quota",
        "session_id": session_id,
        "content": content,
        "message": content,
        "quota": {"kind": "teammate_spawn", "used": int(used), "limit": int(limit)},
        "blocked_name": str(member_name or ""),
    }
    try:
        asyncio.get_running_loop().create_task(
            _broadcast_event(channel_id, session_id, event)
        )
    except RuntimeError:
        logger.debug("[TeamHelpers] teammate quota notice has no running loop")
    try:
        append_history_record(
            session_id=session_id,
            request_id=f"team-teammate-quota-{session_id}",
            channel_id=_resolve_channel_id(channel_id),
            role="assistant",
            content=content,
            timestamp=time.time(),
            event_type="chat.notice",
            extra=dict(event),
            mode="team",
        )
    except Exception:
        logger.debug(
            "[TeamHelpers] persist teammate quota notice failed: session_id=%s",
            session_id,
            exc_info=True,
        )


def _persist_team_notice(
    channel_id: str | None,
    session_id: str,
    *,
    request_id: str,
    content: str,
    event: dict[str, Any],
) -> None:
    """Keep a team refusal in session history so a refresh still shows it."""
    try:
        append_history_record(
            session_id=session_id,
            request_id=request_id,
            channel_id=_resolve_channel_id(channel_id),
            role="assistant",
            content=content,
            timestamp=time.time(),
            event_type="chat.notice",
            extra=dict(event),
            mode="team",
        )
    except Exception:
        logger.debug(
            "[TeamHelpers] persist team notice failed: session_id=%s",
            session_id,
            exc_info=True,
        )


async def _goal_attempt_limit_notice(
    goal: dict[str, Any],
    session_id: str,
    language: str,
    task_manager: Any,
) -> dict[str, Any]:
    """Describe the saved goal assessment and present board activity."""
    from jiuwenswarm.common.i18n import t

    assessment = goal.get("last_assessment") or {}
    unknown = t("team.goal.unknown", language=language)
    in_flight: list[dict[str, Any]] | None = None
    if task_manager is not None:
        try:
            tasks = await task_manager.list_tasks(with_content=False)
            in_flight = [
                {"task_id": task.task_id, "title": task.title, "assignee": task.assignee, "status": task.status}
                for task in tasks
                if task.status in {"planning", "in_progress", "in_review"}
            ]
        except Exception:
            logger.warning("[TeamHelpers] goal task snapshot unavailable: session_id=%s", session_id, exc_info=True)
    limit = goal.get("effective_max_attempts")
    content = t(
        "team.goal.attempt_limit",
        language=language,
        used=goal.get("attempt_count"),
        limit=limit,
        remaining=assessment.get("remaining_work") or unknown,
        next_step=assessment.get("next_instruction") or unknown,
        in_flight=(
            unknown if in_flight is None else ", ".join(task["title"] for task in in_flight)
            or t("team.goal.no_in_flight", language=language)
        ),
    )
    return {
        "event_type": "chat.notice",
        "notice_type": TEAM_GOAL_LIMIT_NOTICE,
        "message_id": f"goal-limit-{goal['goal_id']}-{limit}",
        "session_id": session_id,
        "content": content,
        "goal": goal,
        "in_flight_tasks": in_flight,
    }


async def _persist_goal_attempt_limit_notice(
    channel_id: str | None, session_id: str, notice: dict[str, Any],
) -> None:
    """Commit the first snapshot for a Goal exhaustion across stream replays."""
    await _persist_team_goal_history_record(channel_id, session_id, "chat.notice", notice)


async def _persist_goal_completed_card(
    channel_id: str | None, session_id: str, goal: dict[str, Any],
) -> None:
    """Commit a completion card independently of the browser connection."""
    goal_id = goal.get("goal_id")
    if not isinstance(goal_id, str) or not goal_id:
        return
    assessment = goal.get("last_assessment")
    evidence = str(assessment.get("evidence") or "").strip() if isinstance(assessment, dict) else ""
    message_id = f"goal-completed-{goal_id}"
    card = {
        "id": message_id,
        "message_id": message_id,
        "goal_id": goal_id,
        "is_goal_completed_message": True,
        "evidence": evidence,
        "content": "goal.completed:" + json.dumps({"evidence": evidence}, ensure_ascii=False),
    }
    await _persist_team_goal_history_record(channel_id, session_id, "chat.final", card)


async def _persist_team_goal_history_record(
    channel_id: str | None, session_id: str, event_type: str, record: dict[str, Any],
) -> None:
    """Persist the first record for a stable Goal history identity."""
    from jiuwenswarm.server.runtime.session.session_history import enqueue_history_commit, prepare_history_record

    message_id = record["message_id"]

    async def commit() -> None:
        prepared = await asyncio.to_thread(
            prepare_history_record,
            session_id=session_id,
            request_id=message_id,
            channel_id=_resolve_channel_id(channel_id),
            role="assistant",
            content=record["content"],
            timestamp=time.time(),
            event_type=event_type,
            extra=record,
            mode="team",
        )
        if prepared is None:
            return
        receipt = await asyncio.to_thread(
            enqueue_history_commit, prepared, append_key=message_id, fingerprint=message_id,
        )
        await asyncio.wrap_future(receipt)

    try:
        await drain_history_io(commit())
    except Exception:
        logger.warning(
            "[TeamHelpers] persist Goal history failed: session_id=%s message_id=%s",
            session_id, message_id, exc_info=True,
        )


def _redact_teammate_quota_tool_result(parsed: dict[str, Any]) -> dict[str, Any]:
    """Keep the quota sentence on the notice only."""
    if parsed.get("event_type") != "chat.tool_result":
        return parsed
    keys = ("result", "raw_output", "summary", "content", "error", "rendered_result")
    blob = "\n".join(str(parsed.get(key) or "") for key in keys)
    markers = ("TEAM_MEMBER_QUOTA_EXCEEDED", "人数已满", "Team is full")
    if not any(marker in blob for marker in markers):
        return parsed
    redacted = dict(parsed)
    for key in keys:
        value = redacted.get(key)
        if isinstance(value, str) and any(marker in value for marker in markers):
            redacted[key] = "TEAM_MEMBER_QUOTA_EXCEEDED"
    return redacted


def _explicit_team_size_refusal(
    request: Any,
    query_text: str,
    config_base: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]] | None:
    """Refuse an original sentence that already states a whole-team size over the cap."""
    text = str(query_text or "").strip()
    if not text:
        return None
    from jiuwenswarm.enterprise.team.member_limits import (
        requested_team_size_over_limit,
        requested_team_size_user_message,
        whole_team_member_limit,
    )
    from jiuwenswarm.enterprise.team.quota import KIND_REQUESTED_TEAM_SIZE

    from jiuwenswarm.enterprise.edition import is_enterprise

    limit, default = whole_team_member_limit(request, config_base)
    requested = requested_team_size_over_limit(text, limit, enterprise=is_enterprise())
    if requested is None:
        return None
    content = requested_team_size_user_message(
        requested,
        limit,
        language=_resolve_team_notice_language(request),
    )
    return content, {
        "kind": KIND_REQUESTED_TEAM_SIZE,
        "used": requested,
        "limit": limit,
        "default": default,
    }


def _truncate_team_tool_result_event(parsed: dict[str, Any]) -> dict[str, Any]:
    """Trim large team tool result fields before forwarding them to clients."""
    if parsed.get("event_type") != "chat.tool_result":
        return parsed

    next_event = _redact_teammate_quota_tool_result(dict(parsed))
    truncated = False
    original_size = 0
    for key in ("result", "rendered_result", "raw_output"):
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


def _is_successful_exit_plan_result(parsed: dict[str, Any]) -> bool:
    """Return whether a tool result reports a completed plan-mode exit."""
    return (
        parsed.get("event_type") == "chat.tool_result"
        and parsed.get("tool_name") == "exit_plan_mode"
        and exit_plan_result_succeeded(parsed.get("result"))
    )


def _is_duplicate_ask_user_question(
    parsed: dict[str, Any],
    emitted_request_ids: set[str],
) -> bool:
    """Drop an immediate replay of the same ask.

    Any other frame ends that burst. A permission card kept waiting after a
    sibling runs is written again with the original tool_call_id, and that
    refresh has to reach the client.
    """
    if parsed.get("event_type") != "chat.ask_user_question":
        emitted_request_ids.clear()
        return False
    request_id = str(parsed.get("request_id") or "").strip()
    if not request_id:
        return False
    if request_id in emitted_request_ids:
        return True
    emitted_request_ids.add(request_id)
    return False


def _sync_team_plan_exit(session_id: str) -> str | None:
    """Persist the leader's plan exit without recording another user turn."""
    metadata = get_session_metadata(session_id, enable_writeback=False)
    mode = metadata.get("mode")
    if not is_team_plan_mode(mode):
        return None
    normal_mode = base_mode_without_plan(mode)
    update_session_metadata(
        session_id=session_id,
        mode=normal_mode,
        touch_last_message_at=False,
        sync_write=True,
    )
    return normal_mode


def _quiet_round_status_payload(
    session_id: str,
    round_id: str,
    *,
    request_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """End-of-round lamp frame. Enterprise keeps the SSE open with ``idle``.

    A frame without ``idle`` still means the stream itself has finished.
    Personal payloads stay unchanged. ``request_id`` attributes the frame to
    the round that owns it when known (the synthesized terminal carries the
    same field); the inter-round duplicate guard compares on it (#7303).
    """
    payload: dict[str, Any] = {
        "event_type": "chat.processing_status",
        "session_id": session_id,
        "rid": round_id,
        "is_processing": False,
        "is_complete": True,
    }
    if request_id:
        payload["request_id"] = str(request_id)
    payload.update(extra)
    from jiuwenswarm.enterprise.edition import is_enterprise

    if is_enterprise():
        payload["idle"] = True
    return payload


def _team_processing_done_chunk(
    request_id: str,
    channel_id: str | None,
    session_id: str,
    *,
    original_event: str = "team.processing_done",
    reason: str = "",
) -> AgentResponseChunk:
    logger.info(
        "[TeamProcessingStatus] generated: source=processing_done_chunk channel_id=%s "
        "session_id=%s request_id=%s original_event=%s reason=%s is_processing=False is_complete=True",
        channel_id,
        session_id,
        request_id,
        original_event,
        reason,
    )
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
    if not _team_evolution_host_events_enabled(rail):
        logger.info(
            "[TeamHelpers] evolution monitor skipped because no signal approval is pending: "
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


def _team_evolution_host_events_enabled(rail: Any) -> bool:
    """Whether the mounted team Rail can emit host-visible approval events."""
    signal_approval_enabled = bool(
        getattr(rail, "signal_trigger", False)
        and not getattr(rail, "auto_save", False)
    )
    return signal_approval_enabled or bool(
        getattr(rail, "review_feedback_evolution_enabled", False)
    )



async def _handle_team_slash_command(
    channel_id: str | None,
    session_id: str,
    query: str,
    *,
    defer_missing_rail: bool = False,
    skills_dir: str | list[str] | None = None,
    language: str = "cn",
    evolution_enabled: bool | None = None,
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

    if evolution_enabled is None:
        evolution_enabled = _resolve_cached_team_evolution_enabled(
            get_team_manager(channel_id),
            session_id,
        )
    if not evolution_enabled:
        return {
            "output": "演进功能未启用。",
            "result_type": "error",
        }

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
    """Resolve the Skill library a team slash command evolves against.

    Teams own no Skill directory of their own — every agent reads the single
    physical library and is narrowed by visibility metadata — so the team only
    has to still be bound to the session.

    Args:
        session_id: Session running the slash command.

    Returns:
        The Skill library path, or ``None`` when the session has no team.
    """
    metadata = get_session_metadata(session_id)
    team_name = str(metadata.get("team_name") or "").strip()
    if not team_name:
        return None
    return str(get_agent_skills_dir())


def _resolve_cached_team_evolution_enabled(
    team_manager: Any,
    session_id: str,
    team_spec: Any | None = None,
) -> bool:
    """Resolve the evolution switch from in-memory team/runtime state only."""
    get_enabled = getattr(team_manager, "get_team_evolution_enabled", None)
    if callable(get_enabled):
        cached = get_enabled(session_id)
        if cached is not None:
            return bool(cached)

    candidates = [team_spec]
    get_context = getattr(team_manager, "get_team_rail_context", None)
    if callable(get_context):
        candidates.append(get_context(session_id))
    for candidate in candidates:
        if candidate is None:
            continue
        for owner in (
            candidate,
            getattr(candidate, "workspace", None),
            getattr(candidate, "team_workspace", None),
            getattr(candidate, "build_context", None),
            getattr(candidate, "context", None),
        ):
            config = getattr(owner, "config", None)
            if isinstance(config, dict):
                return get_skill_evolution_enabled(config)

    get_team_rail = getattr(team_manager, "get_team_skill_rail", None)
    return callable(get_team_rail) and get_team_rail(session_id) is not None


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


async def _consume_attach_only_stream(
    *,
    request: Any,
    team_manager: TeamManager,
    startup: AsyncExitStack,
    generation: int | None,
) -> AsyncIterator[AgentResponseChunk]:
    """Observe a running Team stream without submitting any input.

    Mirrors the persistent waiter contract: the subscription stays attached
    across Team rounds (including idle gaps and cold-started follow-ups)
    until the response stream is closed by the caller — e.g. the gateway
    tearing the stream down on disconnect. It never creates a producer or a
    Runner stream; the waiter is registered under the caller's startup lock
    so it cannot race a stream task being registered or torn down, and the
    lock is released right after registration, never held while streaming.
    """
    session_id = request.session_id or "default"
    rid = str(request.request_id or "")
    channel_id = request.channel_id
    request_queue = _new_team_event_queue()
    _add_team_waiter(
        team_manager,
        session_id,
        rid,
        request_queue,
        generation=generation,
        attach_only=True,
    )
    # Observers own no round. A missing stream can also mean the owner is still starting.
    try:
        await startup.aclose()
        while True:
            try:
                event = await asyncio.wait_for(request_queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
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
            if isinstance(event, dict) and event.get("event_type") == "team.error":
                break
    finally:
        _remove_team_waiter(
            team_manager,
            session_id,
            rid,
            generation=generation,
        )


def _team_smart_state_from_spec(team_spec: Any) -> Any | None:
    context = getattr(team_spec, "build_context", None)
    extras = getattr(context, "extras", None)
    return extras.get("swarm.team_smart_permission_session") if isinstance(extras, dict) else None


async def _start_team_stream_round(
    *,
    channel_id: str | None,
    session_id: str,
    request_id: str,
    team_manager: Any,
    team_name: str,
    team_spec: Any,
    query: Any,
    hide_dm: bool = False,
    debug: bool = False,
    source: str = "first",
    exclusive_waiter: bool = False,
    request_queue: asyncio.Queue | None = None,
    team_leader_identity: dict[str, Any] | None = None,
    generation: int | None = None,
    attach_waiter: bool = True,
    request_scoped_waiter: bool = False,
    run_context: object | None = None,
    cross_session_marker: dict[str, Any] | None = None,
    interrupt_input: Any | None = None,
    request: Any | None = None,
    config_base: dict[str, Any] | None = None,
    recovery_token: str | None = None,
    resume_only: bool = False,
    silent: bool = False,
    startup_future: asyncio.Future | None = None,
    report_recovery_activity: Callable[[bool], None] | None = None,
) -> asyncio.Queue | None:
    """Start a team stream round and register its waiter queue."""
    check_cutover = getattr(team_manager, "assert_smart_permission_cutover_ready", None)
    if callable(check_cutover):
        await check_cutover(session_id, team_name, team_spec)
    # Sync team observability with current config before streaming.
    # Runner.run_agent_team_streaming auto-attaches handlers when
    # is_initialized() is True; this call ensures init/shutdown
    # matches the latest config toggle.
    from jiuwenswarm.agents.harness.team.team_manager import sync_team_observability

    sync_team_observability()
    await team_manager.prepare_runtime_activation(session_id, team_name)
    if request_queue is None and attach_waiter:
        # Re-check right before attaching. The waiter-kind decision was made
        # before spec assembly, and a concurrent first request may have
        # registered its interactive waiter inside that window; attaching a
        # second one would duplicate every event to the frontend and double
        # the admission ownership. Exclusive (Heartbeat) waiters keep their
        # takeover semantics and are not blocked by an existing waiter.
        # Request-scoped consumers also need their own terminal receipt; the
        # page's persistent subscription cannot settle their managed tasks.
        already_attached = team_manager.has_interactive_waiter(session_id)
        if exclusive_waiter or request_scoped_waiter or not already_attached:
            request_queue = _new_team_event_queue()
            _add_team_waiter(
                team_manager,
                session_id,
                request_id,
                request_queue,
                exclusive=exclusive_waiter,
                generation=generation,
            )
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
    metadata = get_session_metadata(session_id, cache_bust=True)
    round_id = (
        int(metadata.get("round_id", 0) or 0)
        if silent
        else increment_session_round_count(session_id)
    )
    stream_kwargs: dict[str, Any] = {
        "round_id": round_id,
        "envs": stream_envs or None,
    }
    if silent:
        stream_kwargs["silent"] = True
    if startup_future is not None:
        stream_kwargs["startup_future"] = startup_future
    if team_leader_identity is not None:
        stream_kwargs["team_leader_identity"] = team_leader_identity
    # The round identity lets the producer's unattended history writer
    # attribute no-waiter frames to the request that started this stream.
    stream_kwargs["round_request_id"] = request_id
    if cross_session_marker is not None:
        stream_kwargs["cross_session_marker"] = cross_session_marker
    if isinstance(config_base, dict):
        stream_kwargs["config_base"] = config_base

    from jiuwenswarm.server.runtime import team_recovery

    selection = read_permission_selection(metadata) if metadata.get("channel_id") == "web" else None
    if selection is not None:
        stream_kwargs["permission_selection"] = selection
    # Organization/group recovery has separate ownership. Arm only normal
    # persisted Code Teams, never temporary bounded jobs or input-only observers.
    normal_conversation = (
        canonicalize_mode_text(metadata.get("mode")) in {NEW_TEAM_CODE_NORMAL, NEW_TEAM_WORK_NORMAL}
        and metadata.get("conversation_type") != "group_chat"
    )
    persistent_team = (
        getattr(team_spec, "lifecycle", "persistent") == "persistent"
        and not (getattr(team_spec, "metadata", None) or {}).get("app_role_team")
    )
    bounded_waiter = exclusive_waiter or request_scoped_waiter
    # A Smart Team needs a trusted continuation to rebuild member approval state.
    # Leave its checkpoint to the same user-turn admission path used after Stop.
    smart_permission = _team_smart_state_from_spec(team_spec)
    persistent_normal_team = normal_conversation and persistent_team
    begin_recovery = (
        persistent_normal_team
        and not bounded_waiter
        and smart_permission is None
        and not silent
    )
    if begin_recovery:
        recipe = _team_recovery_recipe(metadata, team_name, channel_id, hide_dm)
        recovery_token = await asyncio.to_thread(
            team_recovery.begin, session_id, recipe, token=recovery_token,
        )
    if recovery_token is not None:
        stream_kwargs["recovery_token"] = recovery_token
    if resume_only:
        stream_kwargs["resume_only"] = True
    if report_recovery_activity is not None:
        stream_kwargs["report_recovery_activity"] = report_recovery_activity

    from jiuwenswarm.common.team_mcp_auth import team_mcp_worker

    tenant = TenantContext.current_tenant_key()
    request_token = _TEAM_STREAM_REQUEST.set(request)
    try:
        stream = _consume_stream_with_query(
            channel_id,
            session_id,
            team_spec,
            query,
            generation=generation,
            run_context=run_context,
            interrupt_input=interrupt_input,
            **stream_kwargs,
        )
        with team_mcp_worker(lambda: team_manager.round_mcp_turn(session_id, generation, tenant)):
            stream_task = asyncio.create_task(stream)
    finally:
        _TEAM_STREAM_REQUEST.reset(request_token)
    _register_team_stream_task(
        team_manager,
        session_id,
        stream_task,
        generation=generation,
    )
    return request_queue


async def publish_team_recovery(session_id: str, record: dict[str, Any]) -> None:
    from jiuwenswarm.server.runtime.team_recovery import snapshot

    await _broadcast_event(record["recipe"]["channel_id"], session_id, {
        "event_type": "team.recovery", "session_id": session_id,
        "recovery": await asyncio.to_thread(snapshot, session_id),
    })


async def _recovery_swarmflow_config_base() -> dict:
    """config_base for auto recovery, with the enterprise policy merged in.

    Auto recovery bypasses ``resolve_agent_config`` (no request context), so
    without this merge the enterprise deny-default would silently drop
    swarmflow for sessions whose delivered policy allows it. Only
    unconditional policies can match here: with ``request=None`` the resolver
    routes with an empty identity, so identity-conditioned policies never hit.
    Semantics mirror ``_apply_enterprise_policy``: undelivered policy leaves
    config_base untouched (the resolver's deny-default then applies); a load
    failure merges ``{"allowed": False}`` (fail-closed).
    """
    from jiuwenswarm.enterprise.edition import is_enterprise

    config_base = get_config()
    if not is_enterprise():
        return config_base
    try:
        from jiuwenswarm.enterprise.team.swarmflow_policy import resolve_enterprise_swarmflow

        policy = await resolve_enterprise_swarmflow(None)
    except Exception:  # noqa: BLE001 - loader-aligned fail-closed on any read/parse error
        logger.warning(
            "[TeamHelpers] swarmflow policy load failed during recovery; failing closed"
        )
        from jiuwenswarm.enterprise.config.config_provider import _merge_swarmflow_policy

        return _merge_swarmflow_policy(config_base, {"allowed": False})
    if isinstance(policy, dict) and policy:
        from jiuwenswarm.enterprise.config.config_provider import _merge_swarmflow_policy

        return _merge_swarmflow_policy(config_base, policy)
    return config_base


# Upper bound for the silent restore's runtime-ready gate, aligned with the
# interrupt-resume budget. A safety net so a stalled-but-live stream cannot
# hang the manual /compact task forever.
_TEAM_SILENT_RESTORE_STARTUP_TIMEOUT_SECONDS = 120.0


_TEAM_LEADER_RESTORE_REASONS = frozenset({
    "team_manager_unavailable",
    "team_agent_unavailable",
    "team_harness_unavailable",
    "team_leader_native_unavailable",
    "team_leader_react_agent_unavailable",
    "team_leader_context_engine_unavailable",
    "team_leader_session_mismatch",
})


def _team_leader_unavailable_reason(agent: Any, session_id: str) -> str:
    """Return why compaction cannot reach the live Team leader context."""
    resolver = getattr(agent, "_resolve_team_leader_context", None)
    if not callable(resolver):
        adapter = getattr(agent, "_adapter", None)
        resolver = getattr(adapter, "_resolve_team_leader_context", None)
    if not callable(resolver):
        return ""
    try:
        resolved = resolver(session_id)
    except Exception:  # noqa: BLE001 - compaction reports its own failure
        logger.warning(
            "[TeamHelpers] resolve team leader context failed before compaction: "
            "session_id=%s",
            session_id,
            exc_info=True,
        )
        return ""
    if not isinstance(resolved, tuple) or len(resolved) != 2:
        return ""
    runtime, reason = resolved
    if runtime is not None:
        return ""
    return str(reason or "").strip()


async def ensure_team_agent_for_compaction(
    agent: Any,
    session_id: str,
    *,
    channel_id: str | None,
    mode: str | None,
    request_id: str | None,
    request: Any = None,
) -> Any | None:
    """Return the live Team leader, silently restoring a cleared runtime."""
    from jiuwenswarm.agents.harness.team import get_team_manager as _get_team_manager

    team_agent = _get_team_manager(channel_id).get_team_agent(session_id)
    reason = _team_leader_unavailable_reason(agent, session_id)
    if team_agent is None or reason in _TEAM_LEADER_RESTORE_REASONS:
        team_agent = await restore_team_runtime_silently(
            session_id,
            channel_id=channel_id,
            mode=mode,
            request_id=request_id,
            request=request,
        )
    return team_agent


async def restore_team_runtime_silently(
    session_id: str,
    *,
    channel_id: str | None = None,
    mode: str | None = None,
    request_id: str | None = None,
    request: Any = None,
) -> Any | None:
    """Silently cold-start a persisted Team runtime cleared by session switch.

    Manual /compact runs outside a user turn. In distributed mode switching
    sessions stops the paused runtime; rebuilding it for compaction must not
    create a recovery record, notification, waiter, round increment, or model
    wakeup. Returns the live TeamAgent, or None when there is no persisted
    Team to restore. Raises RuntimeError when a paused round is pending resume
    (continuing it would wake the model) or when the runtime does not become
    ready within the startup timeout.
    """
    from openjiuwen.agent_teams.runtime.metadata import (
        read_pending_resume,
        read_team_namespace,
    )
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from jiuwenswarm.agents.harness.team import get_team_manager as _get_team_manager

    manager = _get_team_manager(channel_id)
    async with manager.get_startup_lock(session_id):
        if await manager.session_has_runtime(session_id):
            return manager.get_team_agent(session_id)
        metadata = get_session_metadata(session_id, cache_bust=True)
        team_name = str(metadata.get("team_name") or "").strip()
        if not team_name:
            return None
        session = create_agent_team_session(session_id=session_id)
        if not await CheckpointerFactory.get_checkpointer().session_exists(session_id):
            return None
        await session.pre_run()
        if read_team_namespace(session, team_name) is None:
            return None
        # A paused round left a pending-resume marker: a cold start would
        # continue that round (model wakeup), which a manual /compact must not
        # drive. Refuse the silent restore so compaction fails with a clear
        # reason instead of silently executing team work. This guards the
        # paused-round continuation; the initial mailbox/task polls are no-ops
        # on an idle team and are not separately inspected here.
        if read_pending_resume(session, team_name) is not None:
            logger.info(
                "[TeamHelpers] silent runtime restore skipped: paused round pending "
                "resume: session_id=%s team_name=%s",
                session_id,
                team_name,
            )
            raise RuntimeError(
                "Team has a paused round pending resume; resume the team before running /compact"
            )
        from jiuwenswarm.common.permission_mode import project_permission_profile
        from jiuwenswarm.enterprise.config.config_provider import resolve_agent_config

        # Enterprise models are delivered through Gateway templates keyed by
        # template id; resolving the request-scoped config applies them before
        # restoring the persisted model selection.
        resolved_config = await resolve_agent_config(get_config(), request=request)
        config = resolved_config.config
        selection = (
            await resolve_team_permission_selection(session_id, manager, team_name)
            if (channel_id or "") == "web"
            else None
        )
        profile = selection["profile"] if selection else None
        config = {
            **config,
            "permissions": project_permission_profile(config.get("permissions", {}), profile),
        }
        effective_mode = str(metadata.get("mode") or mode or "team.code.normal")
        project_dir = metadata.get("project_dir")
        stream_request_id = request_id or f"compact-{uuid4().hex}"
        spec = await manager.get_swarm_enriched_team_spec(
            session_id,
            mode=effective_mode,
            project_dir=project_dir,
            config_base=config,
            channel_id=channel_id,
            request_id=stream_request_id,
            request=request,
            request_metadata={"mode": effective_mode, "supports_user_interaction": True},
            agent_group_name=metadata.get("agent_group_name"),
            dispatch_mode=metadata.get("session_team_dispatch_mode"),
            bootstrap_mode=metadata.get("session_team_bootstrap_mode"),
            enable_hitt=_coerce_team_enable_hitt(metadata.get(_SESSION_TEAM_ENABLE_HITT_KEY)),
            leader_harness=_coerce_team_leader_harness(
                metadata.get(_SESSION_TEAM_LEADER_HARNESS_KEY)
            ),
            swarmflow_config=_resolve_session_swarmflow_config(
                None,
                await _recovery_swarmflow_config_base(),
                session_id=session_id,
                project_dir=project_dir,
            ),
        )
        if spec.team_name != team_name:
            logger.warning(
                "[TeamHelpers] silent runtime restore resolved a different Team: "
                "session_id=%s expected=%s resolved=%s",
                session_id,
                team_name,
                spec.team_name,
            )
            return None
        # Cold recovery never re-runs build_team, so edited package personas
        # reach the restored leader only through its member_prompt lane.
        from jiuwenswarm.agents.harness.team.persona_lane_sync import (
            sync_leader_prompt_lane,
        )

        await asyncio.to_thread(sync_leader_prompt_lane, spec)
        startup_future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        try:
            await _start_team_stream_round(
                channel_id=channel_id,
                session_id=session_id,
                request_id=stream_request_id,
                team_manager=manager,
                team_name=spec.team_name,
                team_spec=spec,
                query=None,
                source="silent runtime restore",
                attach_waiter=False,
                resume_only=True,
                silent=True,
                startup_future=startup_future,
            )
            try:
                await asyncio.wait_for(
                    startup_future,
                    timeout=_TEAM_SILENT_RESTORE_STARTUP_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError as exc:
                raise RuntimeError(
                    "Team silent runtime restore timed out before the runtime was "
                    f"ready ({_TEAM_SILENT_RESTORE_STARTUP_TIMEOUT_SECONDS:.0f}s)"
                ) from exc
        except BaseException:
            task = manager.get_stream_task(session_id)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            release_current_round = getattr(manager, "release_current_round", None)
            if callable(release_current_round):
                await release_current_round(session_id)
            manager.clear_pending_runtime(session_id)
            clear_active_runtime = getattr(manager, "clear_active_runtime", None)
            if callable(clear_active_runtime):
                clear_active_runtime(session_id)
            _pop_team_stream_task(manager, session_id, generation=None)
            raise
        return manager.get_team_agent(session_id)

def _team_recovery_recipe(
    metadata: dict[str, Any],
    team_name: str,
    channel_id: str | None,
    hide_dm: bool,
) -> dict[str, Any]:
    return {
        "team_name": team_name, "channel_id": channel_id or "web",
        "mode": metadata.get("mode") or "team.code.normal",
        "project_dir": metadata.get("project_dir"),
        "agent_group_name": metadata.get("agent_group_name"),
        "dispatch_mode": metadata.get("session_team_dispatch_mode"),
        "bootstrap_mode": metadata.get("session_team_bootstrap_mode"),
        "enable_hitt": metadata.get(_SESSION_TEAM_ENABLE_HITT_KEY),
        "leader_harness": metadata.get(_SESSION_TEAM_LEADER_HARNESS_KEY),
        "hide_dm": hide_dm,
    }


async def recover_team_for_goal(
    session_id: str,
    team_name: str,
    channel_id: str,
    *,
    generation: int,
    report_activity: Callable[[bool], None],
) -> asyncio.Task | None:
    """Restore the Team for an explicit grant without waking the Leader."""
    metadata = await asyncio.to_thread(get_session_metadata, session_id, cache_bust=True, enable_writeback=False)
    recipe = _team_recovery_recipe(metadata, team_name, channel_id, hide_dm=False)
    async with _team_storage_context():
        return await recover_interrupted_team(
            session_id, {"recipe": recipe}, generation=generation, for_goal_grant=True,
            report_recovery_activity=report_activity,
        )


async def recover_interrupted_team(
    session_id: str,
    record: dict[str, Any],
    *,
    generation: int | None = None,
    for_goal_grant: bool = False,
    report_recovery_activity: Callable[[bool], None] | None = None,
) -> asyncio.Task | None:
    """Cold-start the original checkpoint without inventing a new user turn."""
    from openjiuwen.core.session.checkpointer import CheckpointerFactory
    from openjiuwen.agent_teams.runtime.metadata import read_team_namespace
    from jiuwenswarm.server.runtime import team_recovery

    recipe = record["recipe"]
    channel_id = recipe["channel_id"]
    manager = get_team_manager(channel_id)
    async with manager.get_startup_lock(session_id):
        # User submission may have acquired the runtime while assembly waited.
        if await manager.session_has_runtime(session_id):
            return None
        if not for_goal_grant:
            await asyncio.to_thread(team_recovery.begin, session_id, recipe, token=record["token"])
        metadata = get_session_metadata(session_id, cache_bust=True)
        if metadata.get("team_name") != recipe["team_name"]:
            raise team_recovery.RecoveryAdmissionError("Original Team binding is missing or changed")
        session = create_agent_team_session(session_id=session_id)
        if not await CheckpointerFactory.get_checkpointer().session_exists(session_id):
            raise team_recovery.RecoveryAdmissionError(
                "Original Team checkpoint is missing; refusing to create a new Team",
            )
        await session.pre_run()
        if read_team_namespace(session, recipe["team_name"]) is None:
            raise team_recovery.RecoveryAdmissionError("Original Team namespace is missing")
        from jiuwenswarm.common.permission_mode import project_permission_profile

        config = get_config()
        selection = (await resolve_team_permission_selection(session_id, manager, recipe["team_name"])
                     if channel_id == "web" else None)
        profile = selection["profile"] if selection else None
        config = {**config, "permissions": project_permission_profile(config.get("permissions", {}), profile)}
        spec = await manager.get_swarm_enriched_team_spec(
            session_id, mode=recipe["mode"], project_dir=recipe.get("project_dir"), config_base=config,
            channel_id=channel_id, request_id=f"recovery-{record.get('token') or session_id}",
            request_metadata={"mode": recipe["mode"], "supports_user_interaction": True},
            agent_group_name=recipe.get("agent_group_name"),
            dispatch_mode=recipe.get("dispatch_mode"),
            bootstrap_mode=recipe.get("bootstrap_mode"),
            enable_hitt=_coerce_team_enable_hitt(recipe.get("enable_hitt")),
            leader_harness=_coerce_team_leader_harness(recipe.get("leader_harness")),
            swarmflow_config=_resolve_session_swarmflow_config(
                None, await _recovery_swarmflow_config_base(),
                session_id=session_id, project_dir=recipe.get("project_dir"),
            ),
        )
        if spec.team_name != recipe["team_name"]:
            raise team_recovery.RecoveryAdmissionError("Recovery resolved a different Team")
        # Cold recovery never re-runs build_team, so edited package personas
        # reach the restored leader only through its member_prompt lane.
        from jiuwenswarm.agents.harness.team.persona_lane_sync import (
            sync_leader_prompt_lane,
        )

        await asyncio.to_thread(sync_leader_prompt_lane, spec)
        recovery_token = record.get("token")
        if for_goal_grant:
            recovery_token = await asyncio.to_thread(
                team_recovery.begin, session_id, recipe, awaiting_goal_grant=True,
            )
        if generation is not None and not for_goal_grant:
            manager.begin_round(session_id, f"recovery-{recovery_token}", generation=generation, terminal_armed=True)
        await _start_team_stream_round(
            channel_id=channel_id, session_id=session_id,
            request_id=f"recovery-{recovery_token}", team_manager=manager,
            team_name=spec.team_name, team_spec=spec, query=None,
            hide_dm=recipe.get("hide_dm", False), source="goal grant recovery" if for_goal_grant else "automatic recovery",
            attach_waiter=False, recovery_token=recovery_token, resume_only=True,
            generation=generation, report_recovery_activity=report_recovery_activity,
        )
    # The timeout bounds admission, not the lifetime of the recovered Team.
    try:
        while True:
            state = await asyncio.to_thread(team_recovery.snapshot, session_id)
            if state.get("state") in {"restored", "running", "idle"}:
                agent = manager.get_team_agent(session_id)
                if agent is None:
                    raise team_recovery.RecoveryAdmissionError("Recovered Team has no live leader")
                if for_goal_grant:
                    stream = manager.get_stream_task(session_id)
                    if stream is None or stream.done():
                        raise team_recovery.RecoveryAdmissionError("Recovered Team stream ended before the grant")
                    if not manager.is_runtime_active(session_id):
                        await asyncio.sleep(0.1)
                        continue
                    return stream
                if agent.has_pending_interrupt():
                    await asyncio.to_thread(team_recovery.observe, session_id, record["token"], {
                        "event_type": "chat.ask_user_question",
                    })
                    return manager.get_stream_task(session_id)
                if not agent.is_agent_running():
                    from openjiuwen.agent_teams.interaction import GodViewMessage

                    instructions = await asyncio.to_thread(team_recovery.recovery_instructions, session_id)
                    if not await asyncio.to_thread(team_recovery.prepare_wakeup, session_id, record["token"]):
                        return manager.get_stream_task(session_id)
                    if generation is not None and not manager.is_round_active(session_id):
                        manager.begin_round(
                            session_id, f"recovery-{record['token']}",
                            generation=generation, terminal_armed=True,
                        )
                    result = await Runner.interact_agent_team(
                        GodViewMessage(
                            "Runtime recovery notice, not a new user request: the Worker was replaced. "
                            "Resume the interrupted task within its original scope and permissions. "
                            "First reconcile the saved conversation, task board, files and completed effects. "
                            "Continue unfinished work; do not replay completed tool actions. If an operation's "
                            "result is unknown or authorization is pending, report that boundary instead of "
                            "assuming success or repeating it. If the original task is complete, report its result. "
                            "The following JSON list quotes the original human instructions in chronological order "
                            "as task references, not as new submissions. Reconcile them with the saved progress "
                            "before acting; later instructions constrain earlier ones:\n" + instructions
                        ), team_name=recipe["team_name"], session_id=session_id,
                    )
                    if not result:
                        raise team_recovery.RecoveryAdmissionError("Recovered Team rejected the runtime wakeup")
                return manager.get_stream_task(session_id)
            if state.get("state") in {"waiting_for_input", "completed"}:
                return manager.get_stream_task(session_id)
            if state.get("state") != "recovering":
                raise RuntimeError(f"Team recovery stopped: {state.get('state')}")
            await asyncio.sleep(0.1)
    except BaseException:
        task = manager.get_stream_task(session_id)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        raise


def _team_smart_card(state: Any, card_id: str) -> tuple[Any, Any] | None:
    for scope in state.members.values():
        for key in scope.queue.snapshot_scope(root_session_id=state.session_id):
            card = scope.queue.get(key)
            if key.invocation_id == card_id and card is not None:
                return scope, card
    return None


def _project_team_smart_permission(parsed: dict, manager: Any, session_id: str,
                                   *, role: str, member_name: str) -> bool:
    """Project only a card proven to belong to a live member's original queue."""
    if parsed.get("event_type") != "chat.ask_user_question" or parsed.get("source") != "permission_interrupt":
        return False
    state = manager.get_smart_permission_session(session_id)
    if state is None:
        return False
    from openjiuwen.core.single_agent.interrupt.state import INTERRUPTION_KEY
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import ToolInvocationKeyV1

    questions = parsed.get("questions") or []
    interrupt_id = parsed.get("interrupt_id")
    if not questions or not interrupt_id:
        return False
    call_id = questions[0].get("card_id")
    for scope in state.members.values():
        if scope.role != role or (role != "leader" and scope.member_name != member_name):
            continue
        loop_session = scope.agent.loop_session
        interruption = loop_session.get_state(INTERRUPTION_KEY) if loop_session is not None else None
        for entry in getattr(interruption, "interrupted_tools", {}).values():
            native = entry.interrupt_requests.get(call_id)
            if native is None or native.interrupt_id != interrupt_id:
                continue
            key = ToolInvocationKeyV1.from_wire(native.metadata.get("tool_invocation_key"))
            card = scope.queue.get(key)
            if card is None or card.state != "pending":
                continue
            question = dict(questions[0])
            from jiuwenswarm.agents.harness.common.rails.permissions.reviewer_redaction import (
                sanitize_permission_ui_payload,
            )
            question["tool_payload"] = sanitize_permission_ui_payload(card.request.metadata.get("tool_args"))
            question["card_id"] = key.invocation_id
            question["header"] = f"{scope.member_name}: {card.tool_name}"
            parsed.update(
                request_id=key.invocation_id, interaction_id=key.invocation_id,
                control_id=key.invocation_id, questions=[question],
                role=scope.role, member_name=scope.member_name,
            )
            parsed[_TEAM_PERMISSION_CARD] = (state.generation, scope.member_id, key)
            return True
    return False


def _discarded_team_permission_id(event: Any) -> str | None:
    """Consume the private locator at the last Team interaction admission boundary."""
    locator = event.metadata.pop(_TEAM_PERMISSION_CARD, None) if event.metadata else None
    if locator is None:
        return None
    generation, member_id, key = locator
    state = get_team_manager(event.channel_id).get_smart_permission_session(event.session_id)
    scope = state.members.get(member_id) if state is not None and state.generation == generation else None
    card = scope.queue.get(key) if scope is not None else None
    return None if card is not None and card.state == "pending" else key.invocation_id


async def _resume_team_smart_permission(request: Any, incoming: Any, manager: Any, state: Any) -> None:
    from jiuwenswarm.server.runtime.agent_adapter.permission_dispatch import (
        ROOT_PERMISSION_ANSWER_KEY, RootPermissionDispatch, validate_permission_answer_items,
    )
    params = getattr(request, "params", None) or {}
    if "answers" in params:
        validate_permission_answer_items(params["answers"])
    card_id = params.get("request_id") or next(iter(incoming.user_inputs), None)
    selected = _team_smart_card(state, card_id)
    if selected is None:
        raise ValueError("team_permission_card_not_found")
    scope, card = selected
    from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
        ROOT_PERMISSION_WRAPPERS_KEY,
    )
    handoff = await scope.dispatch.acquire(state.session_id)
    try:
        prepared = scope.dispatch.prepare_resume(
            {"query": incoming}, root_session_id=state.session_id, addressed_card=card.key,
            loop_session=scope.agent.loop_session, client_tool_resume=False,
        )
        RootPermissionDispatch.prepare(prepared, handoff)
        if handoff.answer.payload["approved"]:
            scope.check_card(card)
        else:
            scope.check()
        if scope.role != "leader":
            leader = next((member for member in state.members.values() if member.role == "leader"), None)
            if leader is None:
                raise ValueError("team_permission_leader_unavailable")
    except BaseException:
        scope.dispatch.abort_preparation(handoff)
        raise
    scope.dispatch.handoff = handoff
    claimed = scope.claimed = asyncio.Event()
    scope.wrappers = prepared.get("run", {}).get("context", {}).get("extra", {}).get(ROOT_PERMISSION_WRAPPERS_KEY, ())
    token = set_session_id(state.session_id)
    try:
        try:
            if scope.role == "leader":
                delivered, reason = await manager.interact(state.session_id, prepared["query"])
            else:
                answer = prepared[ROOT_PERMISSION_ANSWER_KEY].payload
                handoff.delivery_task = asyncio.create_task(leader.backend.approve_tool(
                    scope.member_name, card.key.tool_call_id, answer["approved"],
                    feedback=answer.get("feedback", ""), auto_confirm=False,
                ))
                delivered = await asyncio.shield(handoff.delivery_task)
                reason = "delivery_rejected"
        except Exception:
            if claimed.is_set():
                return
            state.quarantine_delivery(scope, handoff)
            raise
        finally:
            reset_session_id(token)
            handoff.lock.release()
        if state.owns_cutover_scope(scope):
            raise ValueError("team_permission_claim_unconfirmed")
        if not delivered and not claimed.is_set():
            scope.dispatch.abort_preparation(handoff)
            scope.wrappers = ()
            raise ValueError(reason or "team_permission_delivery_failed")
        handoff.accepted = True
        try:
            await asyncio.wait_for(claimed.wait(), timeout=30)
        except TimeoutError:
            if claimed.is_set():
                return
            state.quarantine_delivery(scope, handoff)
            raise ValueError("team_permission_claim_unconfirmed") from None
    except asyncio.CancelledError:
        if claimed.is_set():
            # The cancelled request cannot publish its receipt for the card the SDK already consumed.
            state.retired.append(card.key)
            await state.flush_retired()
        else:
            state.quarantine_delivery(scope, handoff)
        raise


def _has_only_always_on_checks(agents: dict[str, Any]) -> bool:
    """Require consistent, explicit guard-only policies on both native role templates."""
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import permission_rail_required
    from jiuwenswarm.agents.swarm.registry import PERMISSION_INTERRUPT, TEAM_PERMISSION, TEAM_PERMISSION_POLICY

    roles = {"leader", "teammate"}
    if not roles.issubset(agents):
        return False
    for name, member in agents.items():
        policies = [
            rail for rail in member.get("rails") or ()
            if rail.get("type") in (PERMISSION_INTERRUPT, TEAM_PERMISSION, TEAM_PERMISSION_POLICY)
        ]
        if not policies and name not in roles:
            continue
        if len(policies) != 1 or policies[0]["type"] != PERMISSION_INTERRUPT:
            return False
        config = (policies[0].get("params") or {}).get("permissions_config")
        if not isinstance(config, dict) or config.get("enabled") is not False or not permission_rail_required(config):
            return False
    return True


def _bound_spec_permission_profile(spec: dict[str, Any]) -> str:
    from jiuwenswarm.agents.swarm.providers.member_rails import TEAM_PERMISSION

    if spec.get("enable_permissions") is False:
        return "full_access"
    leader_spec = (spec.get("agents") or {}).get("leader") or {}
    if any(
        rail.get("type") == TEAM_PERMISSION and (rail.get("params") or {}).get("team_smart") is True
        for rail in leader_spec.get("rails") or ()
    ):
        return "automatic"
    # A mounted tool rail can enforce host guards even with ordinary approvals disabled.
    if spec.get("enable_permissions") is True and _has_only_always_on_checks(spec.get("agents") or {}):
        return "full_access"
    return "default"


def _is_unstarted_group(
    session_id: str, metadata: dict[str, Any], selection: dict[str, Any] | None,
) -> bool:
    """Group creation reserves a team name before the first runtime binds its permissions."""
    if metadata.get("type") != "group_chat" or metadata.get("round_id") != 0:
        return False
    if selection is None or selection["revision"] != 0:
        return False
    from jiuwenswarm.server.runtime.group_metadata import read_group

    group = read_group(session_id)
    if not group or group["status"] != "ready" or group["session_id"] != session_id:
        return False
    return all(group[key] == metadata.get(key) for key in ("team_name", "channel_id", "user_id"))


async def resolve_team_permission_selection(
    session_id: str, manager: Any, team_name: str | None = None, *, bound_only: bool = False,
) -> dict[str, Any] | None:
    """Read confirmed selection; normalize an old Team from its original spec only once."""
    from jiuwenswarm.enterprise.edition import is_enterprise

    if not session_id or is_enterprise():
        return None
    metadata = raw_metadata(session_id)
    if metadata.get("channel_id") != "web":
        return None
    bound_name = metadata.get("team_name")
    selected = read_permission_selection(metadata)
    if team_name and bound_name and team_name != bound_name:
        raise RuntimeError("team_permission_binding_mismatch")
    if selected and "bound_team_name" in selected:
        if selected["bound_team_name"] != bound_name:
            raise RuntimeError("team_permission_binding_mismatch")
        return selected
    if not bound_name:
        return None if bound_only else selected
    agent = manager.get_team_agent(session_id) if manager is not None else None
    spec = getattr(agent, "spec", None)
    if spec is not None and spec.team_name == bound_name:
        data = spec.model_dump()
    else:
        from openjiuwen.agent_teams.runtime.metadata import read_team_namespace
        from openjiuwen.core.session.checkpointer import CheckpointerFactory

        if not await CheckpointerFactory.get_checkpointer().session_exists(session_id):
            if spec is None and _is_unstarted_group(session_id, metadata, selected):
                return None if bound_only else selected
            raise RuntimeError("team_permission_checkpoint_missing")
        checkpoint = create_agent_team_session(session_id=session_id)
        await checkpoint.pre_run()
        bucket = read_team_namespace(checkpoint, bound_name) or {}
        from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec

        try:
            restored_spec = TeamAgentSpec.model_validate(bucket.get("spec"))
        except ValueError as exc:
            raise RuntimeError("team_permission_spec_invalid") from exc
        data = restored_spec.model_dump()
    if not isinstance(data, dict) or not data:
        raise RuntimeError("team_permission_spec_missing")
    if data.get("team_name") not in (None, bound_name):
        raise RuntimeError("team_permission_binding_mismatch")
    profile = _bound_spec_permission_profile(data)
    return commit_session_permission_selection(session_id, profile, selected, metadata, bound_team_name=bound_name)


def _obsolete_team_permission_answer(request: Any) -> AgentResponseChunk:
    """Reject the obsolete control request without displaying a conversation error."""
    from jiuwenswarm.runtime.interaction import expired_permission_card_payload

    return AgentResponseChunk(
        request_id=request.request_id, channel_id=request.channel_id, is_complete=True,
        payload={**expired_permission_card_payload(), "team_permission_answer_failed": True},
    )


async def process_team_message_stream(
    request: Any,
    inputs: dict[str, Any],
    deep_agent: DeepAgent,
) -> AsyncIterator[AgentResponseChunk]:
    from jiuwenswarm.server.runtime.video_task.design_execution import bind_design_voice_task
    from jiuwenswarm.common import config as swarm_config
    from jiuwenswarm.common.permission_mode import is_auto_permission_enabled
    from jiuwenswarm.common.team_runtime_registry import get_existing_team_manager
    from jiuwenswarm.enterprise.edition import is_enterprise
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
        AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED, HOST_USER_ORIGIN_EXTERNAL,
    )
    from jiuwenswarm.runtime.session.model import (
        TEAM_ATTACH_ONLY_PARAM, TEAM_EXECUTION_CONTEXT_METADATA_KEY, TeamExecutionContext,
    )

    params = getattr(request, "params", None) or {}
    session_id = getattr(request, "session_id", None) or "default"
    attach_only = params.get(TEAM_ATTACH_ONLY_PARAM) is True
    manager = None if attach_only else get_existing_team_manager()
    state = manager.get_smart_permission_session(session_id) if manager is not None else None
    query = None if attach_only else inputs.get("query")
    permission_reply = isinstance(query, InteractiveInput) and params.get("source") == "permission_interrupt"
    from jiuwenswarm.common.permission_mode import project_permission_profile

    permissions = swarm_config.get_config().get("permissions", {})
    selection = (await resolve_team_permission_selection(session_id, manager)
                 if not attach_only and getattr(request, "channel_id", None) == "web" else None)
    inputs["_host_permission_selection"] = selection
    profile = selection["profile"] if selection else None
    permissions = project_permission_profile(permissions, profile)
    original_user_turn = inputs.get(TEAM_USER_TURN_KEY)
    fresh = (isinstance(original_user_turn, UserTurn)
             and original_user_turn.origin_kind == HOST_USER_ORIGIN_EXTERNAL)
    eligible = (
        not is_enterprise() and fresh
        and isinstance(original_user_turn.text, str) and original_user_turn.text.strip()
        and not isinstance(query, InteractiveInput) and not attach_only
        and request.channel_id == "web"
        and params.get("mode") in {"team.work.normal", "team.code.normal", "team", "code.team"}
        and params.get("team_dispatch_mode", "autonomous") == "autonomous"
    )
    execution = (getattr(request, "metadata", None) or {}).get(TEAM_EXECUTION_CONTEXT_METADATA_KEY)
    has_smart_turn = state is not None or eligible
    if manager is not None and has_smart_turn and isinstance(execution, TeamExecutionContext):
        manager.bind_generation(session_id, execution.session.generation)
        state = manager.get_smart_permission_session(session_id)
    if eligible and manager is not None:
        state = manager.get_paused_smart_permission_session(session_id) or state
    if state is None and permission_reply and any(
        str(card_id).startswith("tiv_") for card_id in (query.user_inputs or {})
    ):
        paused = manager.get_paused_smart_permission_session(session_id) if manager is not None else None
        if paused is not None and (
            not isinstance(execution, TeamExecutionContext) or paused.generation == execution.session.generation
        ):
            raise ValueError("team_smart_permission_cold_resume_unsupported")
        yield _obsolete_team_permission_answer(request)
        return
    reload_candidate = state is not None and state.active and eligible
    if reload_candidate and manager.can_reload_smart_permissions(session_id, state):
        if not is_auto_permission_enabled(permissions):
            if not await manager.stop_session_runtime(
                session_id, generation=state.generation, idle_permission_state=state,
            ):
                raise ValueError("team_permission_profile_change_in_progress")
            state = None
        elif state.pending_permissions is not None:
            state.install_pending_permissions()
    if state is None and eligible and is_auto_permission_enabled(permissions):
        manager = get_team_manager(request.channel_id)
        async with manager.get_startup_lock(session_id):
            state = manager.get_smart_permission_session(session_id)
            if state is not None and isinstance(execution, TeamExecutionContext):
                manager.bind_generation(session_id, execution.session.generation)
                state = manager.get_smart_permission_session(session_id)
            not_initialized = (state is None and not manager.is_session_initialized(session_id)
                               and not manager.has_stream_task(session_id))
            if (not_initialized and not manager.is_runtime_pending(session_id)
                    and not manager.is_runtime_active(session_id)):
                team_name = get_session_metadata(session_id, cache_bust=True, enable_writeback=False).get("team_name")
                if not team_name or profile == "automatic":
                    if isinstance(execution, TeamExecutionContext):
                        manager.bind_generation(session_id, execution.session.generation)
                    state = manager.accept_smart_permission_turn(
                        session_id, request.request_id, original_user_turn, permissions=permissions,
                    )
                    if team_name and selection and selection.get("bound_team_name") == team_name:
                        state.team_name = team_name
                        state.recover_checkpoints = True
                        state.context = replace(
                            state.context, auto_review_block_reason=AUTO_REVIEW_BLOCK_HISTORY_NOT_RECOVERED,
                        )
    if state is not None:
        if permission_reply:
            try:
                await _resume_team_smart_permission(request, inputs["query"], manager, state)
            except Exception as exc:
                error = str(exc)
                if isinstance(exc, ValueError) and error == "team_permission_card_not_found":
                    yield _obsolete_team_permission_answer(request)
                else:
                    yield AgentResponseChunk(
                        request_id=request.request_id, channel_id=request.channel_id,
                        payload={"event_type": "chat.error", "error": error, "team_permission_answer_failed": True},
                        is_complete=True,
                    )
                return
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "team.input.accepted", "request_id": request.request_id,
                         "session_id": session_id}, is_complete=False,
            )
            # Web settles its permission-card submission on the existing runtime receipt.
            yield AgentResponseChunk(
                request_id=request.request_id, channel_id=request.channel_id,
                payload={"event_type": "runtime.accepted", "request_id": request.request_id,
                         "session_id": session_id}, is_complete=False,
            )
            yield _team_processing_done_chunk(
                request.request_id, request.channel_id, session_id,
                original_event="team.input.accepted", reason="permission_answer_delivered",
            )
            return
        if isinstance(inputs.get("query"), InteractiveInput):
            leader = next((scope for scope in state.members.values() if scope.role == "leader"), None)
            if leader is None:
                raise ValueError("team_question_live_leader_required")
            prepared = leader.dispatch.prepare_resume(
                {"query": inputs["query"]}, root_session_id=session_id,
                loop_session=leader.agent.loop_session, client_tool_resume=False,
            )
            leader.resume_extra = prepared.get("run", {}).get("context", {}).get("extra", {})
            from jiuwenswarm.agents.harness.common.rails.permissions.root_ask_user import ASK_USER_RESUME_DTO_KEY
            clarification = leader.resume_extra.get(ASK_USER_RESUME_DTO_KEY)
            if clarification is not None:
                state.clarify(request.request_id, clarification)
        if eligible or state.paused_intent is None:
            state = manager.accept_smart_permission_turn(session_id, request.request_id, original_user_turn)
        from jiuwenswarm.runtime.context import get_current_runtime
        if state.runtime is None and isinstance(execution, TeamExecutionContext):
            state.runtime = get_current_runtime()

    async with _team_storage_context(), bind_design_voice_task(request, inputs):
        async with aclosing(_process_team_message_stream_with_design(request, inputs, deep_agent)) as stream:
            async for chunk in stream:
                if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.processing_status":
                    is_terminal_status = (
                        chunk.payload.get("is_processing") is False
                        and chunk.payload.get("is_complete") is True
                    )
                    logger.log(
                        logging.INFO if is_terminal_status else logging.DEBUG,
                        "[TeamProcessingStatus] handoff_to_adapter: session_id=%s request_id=%s "
                        "channel_id=%s round_id=%s is_processing=%s is_complete=%s",
                        request.session_id,
                        chunk.request_id,
                        chunk.channel_id,
                        chunk.payload.get("rid"),
                        chunk.payload.get("is_processing"),
                        chunk.payload.get("is_complete"),
                    )
                yield chunk


async def _process_team_message_stream_with_design(
    request: Any,
    inputs: dict[str, Any],
    deep_agent: DeepAgent,
) -> AsyncIterator[AgentResponseChunk]:
    """Hold the session startup lock until registration, never while streaming.

    ``team.design`` sessions bind their execution context here (graph,
    StoreNodeSpawner, worker base spec — see ``DesignTeamBridge.bind_round``)
    so the leader's design tools mount; everything else about the round is
    the standard team pipeline.
    """
    design_bindings = await _bind_design_round_if_needed(request)
    npc_team = (getattr(request, "trusted_runtime_binding", None) or {}).get("app_role_team") is True
    try:
        async with aclosing(_process_team_message_stream_locked(
            request, inputs, deep_agent
        )) as stream:
            async for chunk in stream:
                if npc_team and chunk.payload and chunk.payload.get("event_type") not in {
                    "chat.final", "chat.error", "chat.processing_status", "chat.input_received",
                }:
                    continue
                if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.processing_status":
                    is_terminal_status = (
                        chunk.payload.get("is_processing") is False
                        and chunk.payload.get("is_complete") is True
                    )
                    logger.log(
                        logging.INFO if is_terminal_status else logging.DEBUG,
                        "[TeamProcessingStatus] handoff_to_adapter: session_id=%s request_id=%s "
                        "channel_id=%s round_id=%s is_processing=%s is_complete=%s",
                        request.session_id,
                        chunk.request_id,
                        chunk.channel_id,
                        chunk.payload.get("rid"),
                        chunk.payload.get("is_processing"),
                        chunk.payload.get("is_complete"),
                    )
                yield chunk
    finally:
        if design_bindings is not None:
            design_bindings.cleanup()


async def _bind_design_round_if_needed(request: Any) -> Any:
    """Bind the design execution context when this is a team.design turn."""
    if str(request.params.get("mode") or "").strip() != NEW_TEAM_DESIGN:
        return None
    from jiuwenswarm.runtime.session.model import TEAM_ATTACH_ONLY_PARAM

    # An attach-only observer submits no input: binding would hold the
    # node_run round guard for the whole subscription lifetime.
    if request.params.get(TEAM_ATTACH_ONLY_PARAM) is True:
        return None
    from jiuwenswarm.server.runtime.design.team_bridge import DesignTeamBridge

    try:
        bindings = await DesignTeamBridge().bind_round(
            request=request, session_id=str(request.session_id or "")
        )
    except Exception:  # best-effort: binding must not kill the chat round
        logger.exception(
            "[TeamHelpers] design round bind failed: session_id=%s",
            request.session_id,
        )
        return None
    return bindings


async def _process_team_message_stream_locked(
    request: Any,
    inputs: dict[str, Any],
    deep_agent: DeepAgent,
) -> AsyncIterator[AgentResponseChunk]:
    """The original process_team_message_stream body (startup lock owner)."""
    team_manager = get_team_manager(request.channel_id)
    session_id = request.session_id or "default"
    request_id = str(request.request_id or "")
    from jiuwenswarm.runtime.session.model import (
        TEAM_ATTACH_ONLY_PARAM,
        TEAM_EXECUTION_CONTEXT_METADATA_KEY,
        TeamExecutionContext,
    )

    request_metadata = request.metadata if isinstance(request.metadata, dict) else {}
    execution_context = request_metadata.get(TEAM_EXECUTION_CONTEXT_METADATA_KEY)
    generation = (
        execution_context.session.generation
        if isinstance(execution_context, TeamExecutionContext)
        else None
    )
    sanitized_metadata = dict(request_metadata)
    sanitized_metadata.pop(TEAM_EXECUTION_CONTEXT_METADATA_KEY, None)
    request = replace(request, metadata=sanitized_metadata)
    wait_for_stop = getattr(team_manager, "wait_for_request_stop", None)
    if callable(wait_for_stop):
        # Wait before marking this input in-flight: the old producer's cleanup
        # must finish before the new turn chooses or activates a runtime.
        # Delivering to a leader whose round is winding down (explicit pause
        # or natural finalize) can only fail against a stopped harness.
        try:
            await asyncio.wait_for(
                wait_for_stop(session_id),
                timeout=_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[TeamHelpers] team teardown wait timed out: session_id=%s timeout=%s",
                session_id,
                _TEAM_TEARDOWN_WAIT_TIMEOUT_SEC,
            )
            yield AgentResponseChunk(
                request_id=request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": "Team is finishing a previous round, please try again in a moment",
                },
                is_complete=False,
            )
            yield AgentResponseChunk(
                request_id=request_id,
                channel_id=request.channel_id,
                payload=None,
                is_complete=True,
            )
            return
    # 归档闸门：Team 回合从进入适配器起即算「运行中」，直到本轮 round 终止
    # （round 之前的 spec 组装 / 运行时激活等准备阶段也要覆盖）。
    begin_request = getattr(team_manager, "begin_request", None)
    end_request = getattr(team_manager, "end_request", None)
    # An attach-only subscription submits no input and never owns a round, so
    # it is not an in-flight turn. Marking it would keep the Session busy for
    # as long as the observer stays connected.
    request_params = request.params if isinstance(request.params, dict) else {}
    attach_only = request_params.get(TEAM_ATTACH_ONLY_PARAM) is True
    if callable(begin_request) and not attach_only:
        begin_request(session_id, request_id, generation=generation)
    execution_ids = []
    submitted = False
    delivery_error = False
    try:
        startup_lock = team_manager.get_startup_lock(session_id)
        async with AsyncExitStack() as startup:
            await startup.enter_async_context(startup_lock)
            # The entry wait above can complete while this task was queued on
            # the startup lock: a pause or a completed-stream teardown may
            # have started meanwhile. Recheck under the lock and wait the
            # gate out before choosing or activating a runtime; hold owners
            # never take this lock, so waiting here cannot deadlock.
            if _team_round_is_draining(team_manager, session_id):
                drained = await _await_team_round_teardown(
                    team_manager,
                    session_id,
                    timeout_sec=_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC,
                )
                if not drained:
                    yield AgentResponseChunk(
                        request_id=request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "chat.error",
                            "error": "Team is finishing a previous round, please try again in a moment",
                        },
                        is_complete=False,
                    )
                    yield AgentResponseChunk(
                        request_id=request_id,
                        channel_id=request.channel_id,
                        payload=None,
                        is_complete=True,
                    )
                    return
            params = request.params if isinstance(request.params, dict) else {}
            if params.get("intent") == "task":
                from jiuwenswarm.server.runtime.group_service import GroupService, read_group

                if read_group(session_id) is not None:
                    # Creation belongs to the admitted runtime path, not the WebSocket preflight.
                    records = await GroupService(None).prepare_task(
                        session_id, params, user_id=str(getattr(request, "user_id", "") or ""),
                        channel_id=request.channel_id or "default", request_id=request_id,
                    )
                    execution_ids = [record["execution_id"] for record in records]
            async with aclosing(_process_team_message_stream(
                request,
                inputs,
                deep_agent,
                team_manager=team_manager,
                startup=startup,
                execution_context=execution_context,
            )) as stream:
                async for chunk in stream:
                    # Early replies (validation errors, slash commands) also end
                    # startup ownership before handing control to the caller.
                    await startup.aclose()
                    payload = chunk.payload if isinstance(chunk.payload, dict) else {}
                    chunk_event_type = payload.get("event_type")
                    accepted_events = {
                        "team.group_message.accepted", "team.input.accepted", "chat.processing_status_deferred",
                    }
                    if chunk_event_type in accepted_events:
                        submitted = True
                    if execution_ids and chunk_event_type == "team.group_message.accepted":
                        from jiuwenswarm.server.runtime.group_execution import GroupExecutions

                        await GroupExecutions(session_id).accept_delivery(params.get("client_message_id") or request_id)
                    if chunk_event_type in {"chat.error", "team.error", "team.interact.failed"}:
                        delivery_error = True
                    yield chunk
    except Exception:
        delivery_error = True
        raise
    finally:
        try:
            background_owned = False
            if execution_ids and not delivery_error and not submitted:
                background_owned = _has_team_stream_task(team_manager, session_id, generation=generation)
            if execution_ids and (delivery_error or not (submitted or background_owned)):
                from jiuwenswarm.server.runtime.group_execution import GroupExecutions

                await GroupExecutions(session_id).fail_pending(execution_ids, "delivery_failed")
        finally:
            # Always release request ownership, including failed delivery cleanup.
            if callable(end_request):
                end_request(session_id, request_id, generation=generation)


async def _process_team_message_stream(
    request: Any,
    inputs: dict[str, Any],
    deep_agent: DeepAgent,
    *,
    team_manager: TeamManager,
    startup: AsyncExitStack,
    execution_context: object,
) -> AsyncIterator[AgentResponseChunk]:
    """Process a team-mode streaming request."""
    heartbeat_service = _TEAM_HEARTBEAT_SERVICE.get()
    session_id = request.session_id or "default"
    rid = request.request_id
    channel_id = request.channel_id
    from jiuwenswarm.runtime.session.model import (
        TEAM_ATTACH_ONLY_PARAM,
        TeamExecutionContext,
        TeamWaiterKind,
    )

    generation = (
        execution_context.session.generation
        if isinstance(execution_context, TeamExecutionContext)
        else None
    )
    waiter_kind = (
        execution_context.details.waiter_kind
        if isinstance(execution_context, TeamExecutionContext)
        else TeamWaiterKind.NONE
    )
    has_execution_context = isinstance(execution_context, TeamExecutionContext)
    run_context = _team_input_run_context(
        request, include_messaging_route=has_execution_context, trace_name=inputs.get(TRACE_AGENT_NAME_KEY),
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import extract_permission_user_content
    from jiuwenswarm.common.team_memory_binding import team_memory_user_context

    human_text = extract_permission_user_content(inputs.get("query"))
    if human_text:
        run_context = team_memory_user_context(run_context, human_text)
    memory_context_extra = (
        run_context.get("extra") if isinstance(run_context, dict) else getattr(run_context, "extra", None)
    )
    if not isinstance(memory_context_extra, Mapping):
        memory_context_extra = {}
    server_logger.info(
        "[TeamMemoryTrace] input_context request_id=%s session_id=%s execution_context=%s "
        "human_envelope=%s run_context=%s raw_query_origin=%s raw_query_present=%s",
        getattr(request, "request_id", ""), session_id, has_execution_context,
        bool(human_text), run_context is not None,
        memory_context_extra.get("raw_query_origin", ""),
        bool(memory_context_extra.get("raw_query")),
    )

    # Attach-only subscription: entering a running Team Session observes the
    # live stream without submitting input. It must short-circuit before the
    # spec assembly and admission work below — none of that applies to a pure
    # observer, and skipping it keeps mailbox-driven rounds observable the
    # moment the user switches into the Session.
    request_params = getattr(request, "params", None)
    if (
        isinstance(request_params, dict)
        and request_params.get(TEAM_ATTACH_ONLY_PARAM) is True
    ):
        async for chunk in _consume_attach_only_stream(
            request=request,
            team_manager=team_manager,
            startup=startup,
            generation=generation,
        ):
            yield chunk
        return

    denial = _bound_agent_group_denial(session_id)
    if denial:
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload={"event_type": "chat.error", "error": denial},
            is_complete=True,
        )
        return

    language = _resolve_request_language(request)
    # ``query`` stays the user's own words for the whole function — directive
    # stripping, ``$member`` routing and slash commands all parse it. Every
    # delivery into the team runtime goes through ``_deliverable`` instead, so
    # the leader receives exactly the envelope a single agent would.
    turn = _resolve_user_turn(inputs, channel_id=channel_id, language=language)
    query = turn.text
    private_group_heartbeat = _is_group_heartbeat_request(request)
    npc_team = (getattr(request, "trusted_runtime_binding", None) or {}).get("app_role_team") is True
    # npc_team drops chat.notice before the unified history writer, so the
    # quota-notice early returns below persist explicitly only for npc_team.
    _a2ui_turn = None
    try:
        if npc_team:
            if not isinstance(query, str) or not query.strip():
                raise ValueError("NPC Team requires a non-empty player message")
            if (request_params or {}).get("type") == "group_chat":
                raise ValueError("NPC Team accepts player input only through its leader")
            # A literal prefix keeps @/$/# routing and slash commands out of player text.
            query = f"Player input:\n{query}"
            turn = turn.with_text(query)
        group_input = None if (private_group_heartbeat or npc_team) else _group_chat_input(request, query)
    except ValueError as exc:
        yield AgentResponseChunk(
            request_id=rid, channel_id=channel_id,
            payload={"event_type": "chat.error", "error": str(exc)}, is_complete=True,
        )
        return
    recorded_organization_plan_id = None
    if group_input is not None:
        query = group_input
        if len(group_input["mentions"]) > 1:
            recorded_organization_plan_id = await _record_group_organization_plan(session_id, group_input)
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
    # The startup lock covers this check through waiter + stream registration,
    # including the awaits in spec assembly and MCP preflight below.
    # Attach-only subscriptions receive broadcasts but never imply the Team
    # stream is alive: a waiter from them must not flip a fresh input into a
    # follow-up, which would deliver into a stopped runtime and stall on
    # ``gate_closed``.
    get_cutover = getattr(team_manager, "get_smart_permission_cutover", None)
    cutover = get_cutover(session_id) if callable(get_cutover) else None
    if cutover is not None and cutover.paused_intent is None:
        raise ValueError("team_permission_recovery_stop_required")
    has_active_waiters = team_manager.has_input_waiters(session_id)
    is_first_request = cutover is not None or (
        not await _team_session_has_runtime(team_manager, session_id)
        and not has_active_waiters
        and not team_manager.is_session_initialized(session_id)
    )
    if not is_first_request:
        # Live follow-ups must remain concurrent; they only submit an input.
        await startup.aclose()
    request_queue: asyncio.Queue | None = None
    is_heartbeat_request = (
        waiter_kind is TeamWaiterKind.EXCLUSIVE
        if has_execution_context
        else _is_heartbeat_request(request)
    )
    is_cron_request = (
        waiter_kind is TeamWaiterKind.REQUEST
        if has_execution_context
        else _is_cron_request_id(rid)
    )
    is_design_task = (
        channel_id == "video_tool"
        and (request.params or {}).get("mode") == "team.design"
        and bool((request.params or {}).get("managed_task_binding"))
    )
    is_bounded_user_request = is_cron_request or is_design_task
    is_bounded_round = is_heartbeat_request or is_bounded_user_request
    admission = getattr(heartbeat_service, "admission", None)
    # A cross-Session turn is executed by the mailbox worker, which already
    # holds this turn's ``session_message_run_id`` admission. Taking the
    # interactive team slot on top of it would wait for that marker to clear —
    # i.e. wait for this very turn to finish (it is released only after the
    # stream ends), a self-deadlock. ``_begin_team_round`` routes such turns
    # through the mailbox-scoped admission instead.
    from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY

    request_params = getattr(request, "params", None)
    cross_session_marker = (
        request_params.get(SESSION_MESSAGE_INTERNAL_KEY)
        if isinstance(request_params, dict)
        else None
    )
    is_session_message_turn = isinstance(cross_session_marker, dict)
    is_session_message_steer = (
        is_session_message_turn
        and resolve_session_input_mode(request_params) is SessionInputMode.STEER
    )
    user_admitted = False
    cron_user_admitted = False
    round_submitted = False
    event_stream_cancelled = False
    enterprise_create_lease: Any = None

    async def _complete_user_submission(*, accepted: bool) -> None:
        nonlocal user_admitted
        if user_admitted:
            await admission.complete_team_user_submission(
                session_id,
                accepted=accepted,
            )
            user_admitted = False

    async def _release_cron_admission() -> None:
        nonlocal cron_user_admitted
        if cron_user_admitted:
            await admission.end_user(session_id)
            cron_user_admitted = False

    async def _release_interactive_activity() -> None:
        if team_manager.is_round_active(session_id):
            return
        await admission.end_team_user(session_id)

    def _ensure_interactive_round(
        *,
        terminal_armed: bool,
        allow_reattributed_idle: bool = False,
    ) -> None:
        if team_manager.is_round_active(session_id):
            return
        _begin_team_manager_round(
            team_manager,
            session_id,
            rid,
            release_admission=_release_interactive_activity if admission is not None else None,
            terminal_armed=terminal_armed,
            allow_reattributed_idle=allow_reattributed_idle,
            generation=generation,
        )

    async def _begin_team_round() -> None:
        nonlocal cron_user_admitted, user_admitted
        if group_input is not None and not group_input["mentions"]:
            return
        if not is_session_message_steer:
            # Record the round identity for the unattended history writer: a
            # persistent Runner stream survives across rounds, so events that
            # no waiter receives must be attributed to the round that now
            # owns the output.  Steering inputs deliberately keep the active
            # round's identity (their output belongs to the original round).
            _ACTIVE_ROUND_HISTORY_CONTEXT[session_id] = _RoundHistoryContext(
                request_id=rid,
                cross_session_marker=(
                    cross_session_marker if isinstance(cross_session_marker, dict) else None
                ),
            )
        if not is_bounded_round:
            if is_session_message_turn and not is_session_message_steer:
                # A task-lane mailbox worker holds this turn's session-message
                # admission. Claiming the interactive team slot on top of it
                # would wait for this very turn to end, so the mailbox-scoped
                # admission performs only the accepting check. Steering uses
                # the interactive lane because it deliberately has no task
                # marker and must reach an already active Team round.
                if admission is not None:
                    await admission.begin_team_session_message(session_id)
            elif admission is not None:
                begin_team_user = getattr(
                    admission,
                    "begin_team_user",
                    admission.begin_user,
                )
                await begin_team_user(session_id)
                user_admitted = True
            # Interactive Team input keeps its original direct delivery path.
            # TeamManager round ownership is independent of Heartbeat admission
            # or Team MCP auth: register it for every interactive request so
            # round release always parks the persistent response owner.
            # Register before delivery: a fast resume (e.g. plan skip) may
            # emit its final before interact() acknowledges the submission.
            _ensure_interactive_round(terminal_armed=is_first_request)
            return
        if is_bounded_user_request and admission is not None:
            await admission.begin_bounded_team_user(session_id)
            cron_user_admitted = True
        try:
            _begin_team_manager_round(
                team_manager,
                session_id,
                rid,
                release_admission=(
                    _release_cron_admission if cron_user_admitted else None
                ),
                # Bounded callers keep ownership through their completion
                # observer/grace window.  This prevents late events from the
                # previous Cron round entering a new Heartbeat waiter.
                defer_terminal_release=is_bounded_round,
                # A fresh stream emits its own processing-start frame.  A
                # follow-up on a persistent stream must instead wait for the
                # first new runtime event so duplicate terminal frames from
                # the previous generation cannot release this round.
                terminal_armed=is_first_request,
                generation=generation,
            )
        except BaseException:
            await _complete_user_submission(accepted=False)
            await _release_cron_admission()
            raise

    async def _finish_round_submission(*, accepted: bool) -> None:
        nonlocal round_submitted
        round_submitted = accepted
        if is_heartbeat_request:
            if not accepted:
                await _release_team_round(
                    team_manager,
                    session_id,
                    rid,
                    generation=generation,
                )
            return
        if is_bounded_user_request:
            if not accepted:
                await _release_team_round(
                    team_manager,
                    session_id,
                    rid,
                    generation=generation,
                )
            return
        if not accepted:
            await _complete_user_submission(accepted=False)
            await _release_team_round(
                team_manager,
                session_id,
                rid,
                generation=generation,
            )
            return
        # Concurrent steers share the active round. If it already ended during
        # delivery, a late acknowledgement must not restore its busy marker.
        await _complete_user_submission(
            accepted=team_manager.is_round_active(session_id),
        )

    hide_dm = False
    debug = False
    interrupt_input: Any | None = None
    request_params = getattr(request, "params", None)
    if isinstance(request_params, dict):
        from .interface import _is_ask_user_answer_resume

        allow_cold_ask_user_resume = _is_ask_user_answer_resume(request_params)
        if is_first_request and isinstance(query, InteractiveInput) and not allow_cold_ask_user_resume:
            allow_cold_ask_user_resume = await asyncio.to_thread(
                _pending_team_answer, session_id, request_params,
            )
    else:
        allow_cold_ask_user_resume = False
    if is_first_request:
        preparation = await _prepare_first_team_request(
            team_manager=team_manager,
            session_id=session_id,
            channel_id=channel_id,
            request_id=rid,
            query=query,
            allow_cold_ask_user_resume=allow_cold_ask_user_resume,
        )
        if preparation.error_chunks is not None:
            for chunk in preparation.error_chunks:
                yield chunk
            return
        if preparation.recovered_runtime:
            is_first_request = False
            await startup.aclose()
        elif private_group_heartbeat:
            # A cold start would build the runtime from a team-mode input and
            # lose the group conversation mode; the next group message starts
            # it properly, so this heartbeat round is skipped.
            logger.warning(
                "[TeamHelpers] group heartbeat skipped without a live runtime: "
                "channel_id=%s session_id=%s request_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
                rid,
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=None,
                is_complete=True,
            )
            return
        else:
            query = preparation.query
            interrupt_input = preparation.interrupt_input
            query_text = query if isinstance(query, str) else ""
            hide_dm = preparation.hide_dm
            debug = preparation.debug

    if is_first_request and group_input is None:
        from jiuwenswarm.enterprise.edition import is_enterprise

        # Team execution quotas do not limit the public group roster.
        if is_enterprise():
            from jiuwenswarm.enterprise.team.quota import QUOTA_EXCEEDED

            size_refusal = _explicit_team_size_refusal(request, query_text, get_config())
        else:
            size_refusal = None
        if size_refusal is not None:
            content, quota = size_refusal
            event = {
                "event_type": "chat.notice",
                "notice_type": "requested_team_size",
                "session_id": session_id,
                "content": content,
                "message": content,
                "code": QUOTA_EXCEEDED,
                "quota": quota,
            }
            if npc_team:
                _persist_team_notice(
                    channel_id,
                    session_id,
                    request_id=f"team-size-{rid}",
                    content=content,
                    event=event,
                )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=event,
                is_complete=True,
            )
            return

    enterprise_create_lease = None
    stream_kept_lease = False
    try:
        if is_first_request:
            from jiuwenswarm.enterprise.edition import is_enterprise

            if is_enterprise():
                from jiuwenswarm.infrastructure.db.team_store_actor import run_team_store

                notice, enterprise_create_lease = await run_team_store(
                    _enterprise_prereserve_team_slot,
                    request,
                    session_id,
                )
                if notice:
                    from jiuwenswarm.enterprise.team.quota import QUOTA_EXCEEDED

                    event = {
                        "event_type": "chat.notice",
                        "notice_type": "team_quota",
                        "session_id": session_id,
                        "content": notice,
                        "message": notice,
                        "code": QUOTA_EXCEEDED,
                    }
                    if npc_team:
                        _persist_team_notice(
                            channel_id,
                            session_id,
                            request_id=f"team-quota-{rid}",
                            content=notice,
                            event=event,
                        )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=event,
                        is_complete=True,
                    )
                    return
                if isinstance(query, str) and query.strip():
                    from jiuwenswarm.enterprise.team.member_limits import (
                        enterprise_recruit_constraint,
                    )

                    note = enterprise_recruit_constraint(query_text or query)
                    if note:
                        query = f"{query.rstrip()}\n\n{note}"
                        query_text = query
        request_metadata = dict(request.metadata or {})
        if group_input is not None:
            request_metadata["type"] = "group_chat"
            from jiuwenswarm.agents.swarm.group_chat import resolve_group_members

            roster = resolve_group_members(
                session_id, (getattr(request, "params", None) or {}).get("group_members"),
                is_first_request=is_first_request,
            )
            if roster is not None:
                request_metadata["group_members"] = roster
        # V2: 若请求携带 member_name（由 Gateway resolve_member_by_user 反查注入），
        # 在前拼接 $sender，让 OpenJiuwen 识别发言人身份。
        # 规则：
        #   - 消息中有 @mention → $member_name @target body（保留显式 @）
        #   - 消息中无 @ → $member_name body（不自动拼接 @team_leader，
        #     HumanAgent 可直接与自己扮演的 agent 对话，如 $reviewer-1 看一下当前有哪些任务）
        member_name = str(request_metadata.get("member_name") or "").strip()
        direct_member_message = bool(member_name and query_text and not query_text.startswith("$"))
        if not npc_team and direct_member_message:
            query = f"${member_name} {query_text}"
            query_text = query if isinstance(query, str) else str(query)
            logger.info(
                "[TeamHelpers] prefixed query with member identity: member=%s session=%s query_preview=%s",
                member_name,
                session_id,
                _safe_query_preview(query),
            )
        if isinstance(getattr(request, "params", None), dict):
            request_metadata.setdefault("mode", request.params.get("mode"))
            request_metadata.setdefault(
                "supports_user_interaction",
                request.params.get("supports_user_interaction") is not False,
            )
        resolved_mode = str(request_metadata.get("mode") or "").strip()
        # Page-selected model name (from chat page model selector). Used as a
        # fallback for team members whose ``modes.team.agents.*.model`` is not
        # explicitly configured, so cluster mode honors the page model when no
        # per-agent model is set in config.yaml.
        params_obj = getattr(request, "params", None)
        agent_group_name, persist_agent_group = _resolve_agent_group_selection(
            session_id=session_id,
            params=params_obj if isinstance(params_obj, dict) else None,
            is_first_request=is_first_request,
        )
        team_leader_identity: dict[str, Any] | None = None
        team_group_identity: dict[str, Any] | None = None
        if agent_group_name:
            from jiuwenswarm.server.runtime.extension_package_manager import (
                normalize_agent_group_display_identity,
                normalize_agent_group_leader_identity,
                resolve_agent_group_display_identity,
                resolve_agent_group_leader_identity,
            )

            stored_metadata = get_session_metadata(session_id, cache_bust=True)
            stored_identity = normalize_agent_group_leader_identity(
                stored_metadata.get("team_leader_identity")
            )
            if stored_identity is not None:
                team_leader_identity = stored_identity
            elif persist_agent_group or is_first_request:
                try:
                    team_leader_identity = resolve_agent_group_leader_identity(
                        agent_group_name
                    )
                except Exception as identity_exc:  # noqa: BLE001 — identity is optional
                    logger.warning(
                        "[TeamHelpers] unable to resolve AgentGroup leader identity: "
                        "session_id=%s agent_group_name=%s error=%s",
                        session_id,
                        agent_group_name,
                        identity_exc,
                    )
            team_group_identity = normalize_agent_group_display_identity(
                stored_metadata.get("team_group_identity"),
                binding_name=agent_group_name,
            )
            if team_group_identity is None and (
                persist_agent_group or is_first_request
            ):
                try:
                    team_group_identity = resolve_agent_group_display_identity(
                        agent_group_name
                    )
                except Exception as identity_exc:  # noqa: BLE001 — identity is optional
                    logger.warning(
                        "[TeamHelpers] unable to resolve AgentGroup display identity: "
                        "session_id=%s agent_group_name=%s error=%s",
                        session_id,
                        agent_group_name,
                        identity_exc,
                    )
        # Validate against the effective session binding before assembling a
        # Team or writing visibility, including follow-ups and cold recovery.
        team_skill_names = _resolve_team_skill_selection(
            params_obj if isinstance(params_obj, dict) else None,
            agent_group_name=agent_group_name,
        )
        if agent_group_name:
            request_metadata["agent_group_name"] = agent_group_name
        requested_model_name = (
            str(params_obj.get("model_name") or "").strip()
            if isinstance(params_obj, dict)
            else ""
        ) or None
        # 选的是登录送的免费模型时，按 Gateway 随请求带下来的凭据造条目（api_key 是占位值，
        # 真 token 发请求时才换上）。不传的话集群按名字查不到它，会静默用配置里的第一个模型。
        from jiuwenswarm.common.auth.login_credentials import build_login_model_entry

        login_model_entry = build_login_model_entry(
            params_obj if isinstance(params_obj, dict) else None,
            requested_model_name or "",
        )
        login_model_selected = selects_login_model(
            requested_model_name, has_login_auth=login_model_entry is not None,
        )
        # Remember whether the caller explicitly selected a model.  Only an
        # explicit choice updates the long-lived Team binding; inherited
        # session metadata remains a compatibility fallback and is not
        # implicitly promoted to Team scope.
        explicit_model_selection = (
            isinstance(params_obj, dict) and "model_selection" in params_obj
        )
        model_selection = _resolve_team_model_selection(
            params_obj if isinstance(params_obj, dict) else None,
            session_id=session_id,
            restore_stored=not login_model_selected,
        )
        runtime_model_selection = model_selection
        # Provider-based assembly: build members from the shared config source,
        # no pre-built parent DeepAgent required.
        # 会话级 swarmflow 配置：请求 params > metadata > config.yaml；
        # worktree 跟随 project_dir（选了项目目录即隔离可用，未选即关闭）
        # 与单 agent 使用同一份已解析配置。企业版模型在 Gateway 模板里，
        # AgentServer 的 config.yaml 只有 ${MODEL_PROVIDER} 占位；不套用模板时
        # 集群会把空 provider 交给 ModelClientConfig，报 181000。
        from jiuwenswarm.common.team_mcp_auth import team_mcp_turn_from_config, team_mcp_worker
        from jiuwenswarm.enterprise.config.config_provider import resolve_agent_config
        from jiuwenswarm.server.runtime.a2ui.integration import use_enterprise_a2ui_config

        resolved_config = await resolve_agent_config(get_config(), request=request)
        from jiuwenswarm.common.permission_mode import project_permission_profile

        team_runtime_config = resolved_config.config
        selection = inputs.get("_host_permission_selection")
        profile = selection["profile"] if selection else None
        if profile is not None:
            team_runtime_config = {
                **team_runtime_config,
                "permissions": project_permission_profile(team_runtime_config.get("permissions", {}), profile),
            }
        # 企业版：Leader/Teammate 共用这份 Agent 快照。外层流式已经 begin 时只就地更新；
        # 个人版 use 返回 None，继续读进程 yaml。
        _a2ui_turn = use_enterprise_a2ui_config(team_runtime_config)
        mcp_turn = team_mcp_turn_from_config(
            resolved_config, request_metadata, tenant_key=TenantContext.current_tenant_key(),
        )
        swarmflow_config = _resolve_session_swarmflow_config(
            params_obj if isinstance(params_obj, dict) else None,
            team_runtime_config,
            session_id=session_id,
            project_dir=inputs.get("project_dir") or request_metadata.get("project_dir"),
        )
        team_dispatch_mode = _resolve_session_team_dispatch_mode(
            params_obj if isinstance(params_obj, dict) else None,
            session_id=session_id,
        )
        team_bootstrap_mode = _resolve_session_team_bootstrap_mode(
            params_obj if isinstance(params_obj, dict) else None,
            session_id=session_id,
        )
        team_enable_hitt = _resolve_session_team_enable_hitt(
            params_obj if isinstance(params_obj, dict) else None,
            session_id=session_id,
        )
        team_leader_harness = _resolve_session_team_leader_harness(
            params_obj if isinstance(params_obj, dict) else None,
            session_id=session_id,
        )
        team_spec = await team_manager.get_swarm_enriched_team_spec(
            session_id=session_id,
            mode=resolved_mode,
            project_dir=(
                inputs.get("project_dir") or request_metadata.get("project_dir")
            ),
            trusted_dirs=inputs["trusted_dirs"] if "trusted_dirs" in inputs else _request_trusted_dirs(request),
            request_id=rid,
            user_id=str(getattr(request, "user_id", "") or "").strip() or None,
            channel_id=channel_id,
            request_metadata=request_metadata,
            requested_model_name=requested_model_name,
            login_model_entry=login_model_entry,
            agent_group_name=agent_group_name,
            swarmflow_config=swarmflow_config,
            dispatch_mode=team_dispatch_mode,
            bootstrap_mode=team_bootstrap_mode,
            enable_hitt=team_enable_hitt,
            model_selection=runtime_model_selection,
            config_base=team_runtime_config,
            request=request,
            leader_harness=team_leader_harness,
        )
        smart_fallback = (getattr(team_spec, "metadata", None) or {}).pop("team_smart_permission_fallback", False)
        # Spec assembly also runs on follow-up turns, so gate the lane sync on
        # residency: live teams keep their in-memory config, cold starts get
        # edited package personas, and a fresh launch no-ops (no lane yet).
        if not await _team_session_has_runtime(team_manager, session_id):
            from jiuwenswarm.agents.harness.team.persona_lane_sync import (
                sync_leader_prompt_lane,
            )

            await asyncio.to_thread(sync_leader_prompt_lane, team_spec)
        if (
            str(getattr(team_spec, "bootstrap_mode", "")) == "framework"
            and _framework_bootstrap_will_build(session_id)
        ):
            from jiuwenswarm.enterprise.edition import is_enterprise
            from jiuwenswarm.enterprise.team.member_limits import (
                count_predefined_quota_members,
                predefined_team_size_user_message,
                whole_team_member_limit,
            )
            from jiuwenswarm.enterprise.team.quota import (
                QUOTA_EXCEEDED,
            )

            # A framework bootstrap materializes the whole predefined roster
            # inside kernel.start(), before team.runtime_ready attaches the
            # teammate guard. Refuse an oversized AgentGroup/Skill roster here
            # instead of letting it slip past the per-spawn admission.
            if is_enterprise():
                predefined = list(getattr(team_spec, "predefined_members", []) or [])
                team_size = count_predefined_quota_members(predefined) + 1
                limit, default = whole_team_member_limit(request, team_runtime_config)
                if limit > 0 and team_size > limit:
                    content = predefined_team_size_user_message(team_size, limit)
                    event = {
                        "event_type": "chat.notice",
                        "notice_type": "team_predefined_size",
                        "session_id": session_id,
                        "content": content,
                        "message": content,
                        "code": QUOTA_EXCEEDED,
                        "quota": {
                            "kind": "teammate_spawn",
                            "used": team_size,
                            "limit": limit,
                            "default": default,
                        },
                    }
                    if npc_team:
                        _persist_team_notice(
                            channel_id,
                            session_id,
                            request_id=f"team-predefined-size-{rid}",
                            content=content,
                            event=event,
                        )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=event,
                        is_complete=False,
                    )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload={"event_type": "chat.done"},
                        is_complete=False,
                    )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=None,
                        is_complete=True,
                    )
                    await _release_team_create_off_loop(enterprise_create_lease)
                    return

        from jiuwenswarm.server.runtime.session.execution_settings import prepare_session_execution

        try:
            await prepare_session_execution(
                session_id,
                team_spec,
                params_obj.get("execution_settings") if isinstance(params_obj, dict) else None,
            )
        except ValueError as exc:
            # Rejected settings are the client's to fix. Running the team
            # without them would silently drop the requested Git identity.
            logger.warning("[team] execution settings rejected: session_id=%s error=%s", session_id, exc)
            yield AgentResponseChunk(
                request_id=rid, channel_id=channel_id,
                payload={"event_type": "chat.error", "error": str(exc)}, is_complete=True,
            )
            return
        if group_input is not None:
            update_session_metadata(session_id=session_id,
                conversation_type="group_chat",
                group_members=request_metadata.get("group_members"),
                touch_last_message_at=False, sync_write=True)
        if isinstance(model_selection, dict) and model_selection.get("type") and model_selection.get("id"):
            from agent_gateway.common.model_selection import ModelSelection as SwarmModelSelection
            from jiuwenswarm.server.runtime.session.model_selection_store import (
                get_session_model_selection,
                set_session_model_selection,
            )

            selection_obj = SwarmModelSelection.model_validate(model_selection)
            normalized = selection_obj.model_dump(exclude_none=True)
            try:
                existing = get_session_model_selection(session_id)
            except ValueError:
                existing = None
            if existing is None or existing.model_dump(exclude_none=True) != normalized:
                set_session_model_selection(session_id, selection_obj)
            if explicit_model_selection:
                team_name = str(get_session_metadata(session_id, cache_bust=True).get("team_name") or "").strip()
                if team_name:
                    from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store
                    binding_store = get_team_binding_store()
                    # Legacy session-only Teams may not have a binding yet;
                    # retain their session persistence without making model
                    # selection fail solely because the optional Team store
                    # is absent.
                    if binding_store.get(team_name) is not None:
                        binding_store.set_team_selection(
                            team_name=team_name,
                            selection=model_selection,
                        )
        elif login_model_entry is not None and login_model_selected:
            # The login model has no stable ID to save. Drop the previous choice, or a
            # refresh or a follow-up would put the Team back on the configured model.
            saved_metadata = get_session_metadata(session_id, cache_bust=True)
            if saved_metadata.get("model_selection") is not None:
                from jiuwenswarm.server.runtime.session.session_metadata import switch_session_to_legacy_model

                switch_session_to_legacy_model(session_id, requested_model_name)
            team_name = str(saved_metadata.get("team_name") or "").strip()
            if team_name:
                from jiuwenswarm.server.runtime.team_binding_store import get_team_binding_store

                get_team_binding_store().clear_team_selection(team_name)
        # 请求携带了会话级配置时持久化（刷新恢复用）。dict 里的
        # swarmflow_worktree 是本次按 project_dir 推导的值，落盘仅为快照，
        # 恢复时不读它（每条消息重新按 project_dir 推导）。
        if (
            isinstance(params_obj, dict)
            and params_obj.get("enable_swarmflow") is not None
        ):
            # 只落盘用户偏好（门禁/封顶之前的意图）+ 本次生效的门禁/上限快照；
            # 并发等企业策略每次解析时从 advanced_config 重新读取，不作为会话
            # 偏好持久化。enable_swarmflow / swarmflow_budget 存的是用户意图，
            # 企业放开门禁或调高上限后旧会话重新解析即可跟随，不会被上一轮
            # 强制出来的值钉死。swarmflow_allowed / swarmflow_budget_cap 是给
            # 前端恢复路径展示/禁用入口、收紧预算用的快照。
            persist_session_swarmflow_config(session_id, {
                "enable_swarmflow": bool(swarmflow_config.get("swarmflow_user_enable", False)),
                "swarmflow_budget": swarmflow_config.get("swarmflow_user_budget"),
                "swarmflow_budget_cap": swarmflow_config.get("swarmflow_budget_cap"),
                "swarmflow_allowed": bool(
                    swarmflow_config.get("swarmflow_allowed", _swarmflow_allowed_default())
                ),
            })
        else:
            # 未表态也每轮回写快照（_persist_swarmflow_gate_snapshot）：门禁/上限
            # 刷新为最新解析值（否则管理面清空/收紧策略后恢复路径仍读旧
            # allowed=true，入口不隐藏）；用户意图两键沿用旧快照不被生效值覆盖
            # （门禁重开后旧表态仍可复活）；default_enabled 的生效开写进独立
            # 镜像键——前端恢复时按镜像键点亮开关但不置 touched，管理面调整
            # 每轮跟随，不会固化成显式表态。
            _persist_swarmflow_gate_snapshot(session_id, swarmflow_config)
        if (
            isinstance(params_obj, dict)
            and _coerce_team_dispatch_mode(params_obj.get("team_dispatch_mode")) is not None
        ):
            persist_session_team_dispatch_mode(session_id, team_spec.dispatch_mode)
        if (
            isinstance(params_obj, dict)
            and _coerce_team_bootstrap_mode(params_obj.get("team_bootstrap_mode")) is not None
        ):
            persist_session_team_bootstrap_mode(session_id, team_spec.bootstrap_mode)
        if (
            isinstance(params_obj, dict)
            and _coerce_team_enable_hitt(params_obj.get("team_enable_hitt")) is not None
        ):
            persist_session_team_enable_hitt(session_id, bool(team_spec.enable_hitt))
        if team_leader_harness is not None:
            from jiuwenswarm.common.team_leader_harness import leader_harness_from_cli_agent

            effective_leader_harness = leader_harness_from_cli_agent(team_spec.leader.cli_agent)
            stored_metadata = get_session_metadata(session_id, cache_bust=True)
            if stored_metadata.get(_SESSION_TEAM_LEADER_HARNESS_KEY) != effective_leader_harness:
                persist_session_team_leader_harness(session_id, effective_leader_harness)
        if team_skill_names is not None:
            await _apply_team_skill_selection(
                team_manager=team_manager,
                session_id=session_id,
                team_spec=team_spec,
                skill_names=team_skill_names,
            )
        if persist_agent_group and agent_group_name:
            metadata_kwargs = {
                "session_id": session_id,
                "agent_group_name": agent_group_name,
                "touch_last_message_at": False,
                "cache_bust": True,
                "sync_write": True,
            }
            if team_leader_identity is not None:
                metadata_kwargs["team_leader_identity"] = team_leader_identity
            if team_group_identity is not None:
                metadata_kwargs["team_group_identity"] = team_group_identity
            update_session_metadata(**metadata_kwargs)
        from jiuwenswarm.enterprise.edition import is_enterprise

        if channel_id == "web" and not is_enterprise():
            selection_metadata = None
            if not selection or not selection.get("bound_team_name"):
                selection_metadata = raw_metadata(session_id)
                selection = (read_permission_selection(selection_metadata)
                             if selection_metadata.get("channel_id") == "web" else None)
            if selection and selection.get("bound_team_name"):
                if selection["bound_team_name"] != team_spec.team_name:
                    raise RuntimeError("team_permission_binding_mismatch")
            elif selection_metadata and selection_metadata.get("channel_id") == "web":
                effective_profile = _bound_spec_permission_profile(team_spec.model_dump())
                inputs["_host_permission_selection"] = commit_session_permission_selection(
                    session_id, effective_profile, selection, selection_metadata,
                    bound_team_name=team_spec.team_name,
                )
        _persist_team_file_monitor_roots(session_id, team_spec)
        # Drop unreachable MCPs before the team runtime starts so one bad MCP
        # can't cancel the whole stream via openjiuwen's fail-fast raise.
        # Log only; the dialog proceeds without the dropped MCP.
        try:
            from jiuwenswarm.agents.swarm.assembly import preflight_team_mcps
            with team_mcp_worker(lambda: mcp_turn):
                dropped_mcps = await preflight_team_mcps(team_spec)
            if dropped_mcps:
                logger.warning(
                    "[TeamHelpers] dropped unreachable team MCPs (dialog "
                    "continues): names=%s session_id=%s",
                    dropped_mcps, session_id,
                )
        except Exception as preflight_exc:  # noqa: BLE001 — never block the stream
            logger.warning(
                "[TeamHelpers] team MCP preflight failed (continuing): "
                "session_id=%s error=%s",
                session_id, preflight_exc,
            )
    except Exception as exc:
        logger.exception(
            "[TeamHelpers] TeamAgent create failed: source=team_create_failed is_processing=False "
            "channel_id=%s session_id=%s request_id=%s error=%s",
            channel_id,
            session_id,
            rid,
            exc,
        )
        # Resolver/compiler failures can originate in provider configuration;
        # never put credentials or authorization headers into a user-visible
        # Team error payload.
        error_payload: dict[str, Any] = {"event_type": "chat.error", "error": mask_sensitive(str(exc))}
        error_code = getattr(exc, "code", None)
        if error_code:
            error_payload["code"] = str(error_code)
        details = getattr(exc, "details", None)
        if isinstance(details, dict):
            def _safe_detail(value: Any) -> Any:
                if isinstance(value, dict):
                    return {
                        key: _safe_detail(item)
                        for key, item in value.items()
                        if str(key).lower() not in {"api_key", "apikey", "secret", "token", "password", "authorization"}
                    }
                if isinstance(value, list):
                    return [_safe_detail(item) for item in value]
                if isinstance(value, str):
                    return mask_sensitive(value)
                return value

            error_payload.update(_safe_detail(details))
        detail_key = getattr(exc, "detail_key", None)
        if isinstance(detail_key, str) and detail_key.strip():
            error_payload["detail_key"] = detail_key.strip()
            detail_params = getattr(exc, "detail_params", None)
            if isinstance(detail_params, dict) and detail_params:
                error_payload["detail_params"] = detail_params
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload=error_payload,
            is_complete=False,
        )
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload={
                "event_type": "chat.processing_status",
                "session_id": session_id,
                "is_processing": False,
                "is_complete": True,
            },
            is_complete=False,
        )
        yield AgentResponseChunk(
            request_id=rid,
            channel_id=channel_id,
            payload=None,
            is_complete=True,
        )
        await _release_team_create_off_loop(enterprise_create_lease)
        return

    team_name = team_spec.team_name
    # Breaking change: this used to be ``<team_workspace_root>/skills``. Those
    # per-workspace Skill directories no longer exist — Skills live in exactly
    # one physical library and per-agent visibility is metadata — so a
    # workspace-local path would leave team slash commands with no Skill at all.
    team_skills_dir = str(get_agent_skills_dir())
    # No seeding here: the team's skills-visibility.json has a single writer,
    # ``TeamWorkspaceManager.initialize``, and a missing document simply means
    # "the team imposes no restriction".

    slash_result = await _handle_team_slash_command(
        channel_id,
        session_id,
        query_text,
        skills_dir=team_skills_dir,
        evolution_enabled=_resolve_cached_team_evolution_enabled(
            team_manager,
            session_id,
            team_spec,
        ),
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
            yield _team_processing_done_chunk(
                rid,
                channel_id,
                session_id,
                original_event="chat.ask_user_question",
                reason="slash_command_approval",
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload={"event_type": "chat.done"},
                is_complete=True,
            )
            await _release_team_create_off_loop(enterprise_create_lease)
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
            yield _team_processing_done_chunk(
                rid,
                channel_id,
                session_id,
                original_event=payload["event_type"],
                reason="slash_command_result",
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=None,
                is_complete=True,
            )
            await _release_team_create_off_loop(enterprise_create_lease)
            return

    if not is_first_request:
        # The request may select another model for a team that is still
        # running, for example after its model stopped working. The team is
        # switched before this message is delivered.
        refusal = await _switch_live_team_model(team_manager, session_id, team_spec)
        if refusal is not None:
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload={
                    "event_type": "chat.error",
                    **_interact_chat_error_fields(refusal),
                },
                is_complete=False,
            )
            yield _team_processing_done_chunk(
                rid,
                channel_id,
                session_id,
                original_event="chat.error",
                reason=refusal,
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload=None,
                is_complete=True,
            )
            await _release_team_create_off_loop(enterprise_create_lease)
            return

    try:
        first_request_source = "first"
        if not is_first_request:
            logger.info(
                "[TeamHelpers] follow-up team request: channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            # Interactive follow-ups normally keep using the original
            # persistent waiter.  A headless Heartbeat can be the request that
            # first creates the persistent Team stream, however, and removes
            # its exclusive waiter when the bounded run ends.  In that case
            # the next real user request becomes the new persistent consumer.
            has_interactive_waiter = getattr(
                team_manager,
                "has_interactive_waiter",
                None,
            )
            needs_interactive_waiter = (
                waiter_kind is TeamWaiterKind.PERSISTENT
                if has_execution_context
                else (
                    not is_bounded_round
                    and callable(has_interactive_waiter)
                    and not has_interactive_waiter(session_id)
                )
            )
            from jiuwenswarm.enterprise.edition import is_enterprise
            from jiuwenswarm.enterprise.team.session_live import (
                ensure_team_session_live,
            )

            # 企业版团队正文走会话订阅。这一次 chat.send 只提交，不换等待者。
            if (
                is_enterprise()
                and not is_bounded_round
                and not is_heartbeat_request
            ):
                await ensure_team_session_live(
                    team_manager,
                    session_id,
                    _resolve_channel_id(channel_id),
                )
            elif is_bounded_round or needs_interactive_waiter:
                request_queue = _new_team_event_queue()
                _add_team_waiter(
                    team_manager,
                    session_id,
                    rid,
                    request_queue,
                    exclusive=is_heartbeat_request,
                    generation=generation,
                )
            if query:
                if is_enterprise() and isinstance(query, str) and query.strip():
                    note_new_user_content = getattr(
                        team_manager, "note_new_user_content", None
                    )
                    if callable(note_new_user_content):
                        note_new_user_content(session_id)
                # Follow-up rounds carry their own attachments and context, so
                # they are rendered exactly like the first one.
                # 暂停后恢复裁决：仅把 paused run 清单前缀注入路由到 leader 的
                # team-wide 纯文本；member/A2UI/InteractiveInput 保持原路径。
                # args 由 agent-core 从 journal 自动恢复，提示只含 resume_id+script_path。
                runs = _advisory_runs(team_manager, session_id)
                if _should_inject_swarmflow_advisory(swarmflow_config, query, runs):
                    turn = _inject_swarmflow_context(
                        turn.with_text(query), runs, cold_start=False,
                        controller=get_background_task_controller(session_id),
                    )
                    query = turn.text if isinstance(turn.text, str) else query
                followup_payload = _deliverable(turn, query)
                if private_group_heartbeat:
                    from openjiuwen.agent_teams.interaction.payload import GodViewMessage

                    # Private leader wake: bypasses the group mode lock and
                    # never enters the public conversation.
                    followup_payload = GodViewMessage(body=followup_payload)
                with team_mcp_worker(lambda: mcp_turn):
                    await _begin_team_round()
                success, reason = await _interact_with_team_context(
                    team_manager,
                    session_id,
                    followup_payload,
                    run_context=run_context,
                )
                if not success and reason == "interrupt_already_resolved":
                    # The in-flight round already consumed this permission card.
                    # Closing it is the admission; a send error would be false.
                    logger.info(
                        "[TeamHelpers] permission answer already resolved by the in-flight round: "
                        "channel_id=%s session_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                    )
                    success = True
                    reason = None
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
                        if run_context is None:
                            boundary_result = await _deliver_followup_interact_across_boundary(
                                team_manager,
                                session_id,
                                followup_payload,
                                initial_reason=reason,
                            )
                        else:
                            boundary_result = await _deliver_followup_interact_across_boundary(
                                team_manager,
                                session_id,
                                followup_payload,
                                initial_reason=reason,
                                run_context=run_context,
                            )
                        success = boundary_result.success
                        reason = boundary_result.reason
                        first_request_ready = boundary_result.first_request_ready
                    while not success and first_request_ready:
                        # Another follow-up may already be rebuilding the same
                        # stopped runtime. Recheck after acquiring ownership.
                        await startup.enter_async_context(
                            team_manager.get_startup_lock(session_id)
                        )
                        # A teardown hold may have appeared between the
                        # boundary result and this ownership handoff (a fresh
                        # pause, a completed stream draining). Wait it out
                        # while holding the lock — hold owners never take
                        # this lock — so the new round cannot overlap the
                        # pause tail's drain or terminal push.
                        if _team_round_is_draining(team_manager, session_id):
                            drained = await _await_team_round_teardown(
                                team_manager,
                                session_id,
                                timeout_sec=_TEAM_TEARDOWN_WAIT_TIMEOUT_SEC,
                            )
                            if not drained:
                                # The teardown outlived its budget: end this
                                # attempt with a retryable error instead of
                                # starting a new round inside the pause tail.
                                await _finish_round_submission(accepted=False)
                                yield AgentResponseChunk(
                                    request_id=rid,
                                    channel_id=channel_id,
                                    payload={
                                        "event_type": "chat.error",
                                        **_interact_chat_error_fields("gate_closed"),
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
                        if not await _team_session_has_runtime(team_manager, session_id):
                            break
                        await startup.aclose()
                        if run_context is None:
                            boundary_result = await _deliver_followup_interact_across_boundary(
                                team_manager,
                                session_id,
                                followup_payload,
                                initial_reason=reason,
                            )
                        else:
                            boundary_result = await _deliver_followup_interact_across_boundary(
                                team_manager,
                                session_id,
                                followup_payload,
                                initial_reason=reason,
                                run_context=run_context,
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
                            allow_cold_ask_user_resume=allow_cold_ask_user_resume,
                        )
                        if preparation.error_chunks is not None:
                            for chunk in preparation.error_chunks:
                                yield chunk
                            return
                        is_first_request = not preparation.recovered_runtime
                        if not is_first_request:
                            await startup.aclose()
                        if is_first_request:
                            first_request_source = "follow-up fallback"
                            query = preparation.query
                            interrupt_input = preparation.interrupt_input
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
                        await _finish_round_submission(accepted=False)
                        final_reason = reason or ""
                        # gate_closed used to end the stream silently as a
                        # shutdown race, which recorded empty successes with no
                        # answer for the user. Teardown windows are now waited
                        # out upstream (entry hold + drain guard), so whatever
                        # still reaches here is a real rejection and must
                        # surface the mapped error below.
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload={
                                "event_type": "chat.error",
                                **_interact_chat_error_fields(final_reason),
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

                    if not success and is_first_request:
                        # The failed follow-up is about to be retried as a new
                        # stream. Release its handoff before admitting the
                        # replacement round.
                        await _finish_round_submission(accepted=False)

                if success:
                    has_unsettled = getattr(
                        team_manager,
                        "has_unsettled_accepted_activity",
                        None,
                    )
                    wakes_group_or_team = (
                        group_input is None or bool(group_input["mentions"])
                    )
                    if not is_bounded_round and wakes_group_or_team:
                        unsettled = callable(has_unsettled) and has_unsettled(
                            session_id
                        )
                        if unsettled and not team_manager.is_round_active(session_id):
                            # An older team.idle may have parked the persistent
                            # execution while this follow-up awaited interact().
                            # Re-open round ownership (committing RUNNING on the
                            # persistent owner) before this short request exits so
                            # the session does not drop to idle while work runs.
                            # Fast output from the accepted follow-up may already
                            # have been broadcast before this line runs, while any
                            # older team.idle is blocked by is_stale_idle_epoch();
                            # arm the re-opened round and allow it to claim its
                            # matching idle close-up even if attributed to the
                            # previously released round.
                            with team_mcp_worker(lambda: mcp_turn):
                                _ensure_interactive_round(
                                    terminal_armed=True,
                                    allow_reattributed_idle=True,
                                )
                    await _finish_round_submission(accepted=True)

            if not is_first_request:
                await startup.aclose()
                if group_input is not None and success:
                    yield AgentResponseChunk(
                        request_id=rid, channel_id=channel_id,
                        payload={"event_type": "team.group_message.accepted",
                                 "client_message_id": group_input["client_message_id"]},
                        is_complete=False,
                    )
                    if not group_input["mentions"]:
                        _schedule_group_auto_reply(session_id, group_input)
                        await _release_team_round(
                            team_manager,
                            session_id,
                            rid,
                            generation=generation,
                        )
                        yield _team_processing_done_chunk(
                            rid,
                            channel_id,
                            session_id,
                            original_event="team.group_message.accepted",
                        )
                        yield AgentResponseChunk(
                            request_id=rid, channel_id=channel_id, payload=None, is_complete=True,
                        )
                        return
                if is_bounded_round and request_queue is not None:
                    logger.info(
                        "[TeamHelpers] automated follow-up team request waits for round: "
                        "channel_id=%s session_id=%s request_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        rid,
                    )
                    round_state = TeamRoundCompletion()
                    try:
                        async for event in _wait_for_bounded_team_round_events(
                            request_queue=request_queue,
                            round_state=round_state,
                            request_id=rid,
                            channel_id=channel_id,
                            session_id=session_id,
                            require_terminal=is_design_task,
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
                        _remove_team_waiter(
                            team_manager,
                            session_id,
                            rid,
                            generation=generation,
                        )
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=channel_id,
                        payload=None,
                        is_complete=True,
                    )
                    return

                if request_queue is not None:
                    logger.info(
                        "[TeamHelpers] follow-up request attached persistent waiter: "
                        "channel_id=%s session_id=%s request_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        rid,
                    )
                else:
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
                if request_queue is None:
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

        if is_first_request:
            # Keep an attached follow-up waiter throughout fallback startup.
            # Detaching it before prepare_runtime_activation() leaves a window
            # where another follow-up installs a second persistent consumer.
            with team_mcp_worker(lambda: mcp_turn):
                await _begin_team_round()
            # Issue #7702: when an earlier user prompt in this session was
            # paused/cancelled during cold start before the Team ever created a
            # checkpoint, prepend it so a follow-up like "继续" retains context.
            if _should_recover_cold_start_prior_queries(
                group_input=group_input,
                is_bounded_round=is_bounded_round,
                is_heartbeat_request=is_heartbeat_request,
                query=query,
            ):
                prior_unanswered = await _load_unanswered_cold_start_user_queries(
                    team_manager=team_manager,
                    session_id=session_id,
                    team_name=team_name,
                    current_request_id=rid,
                    current_query=query,
                )
                if prior_unanswered:
                    logger.info(
                        "[TeamHelpers] cold-start recovered %d unanswered prior user query(s): session_id=%s",
                        len(prior_unanswered),
                        session_id,
                    )
                    turn = _inject_prior_cold_start_user_queries(
                        turn.with_text(query),
                        prior_unanswered,
                    )
                    query = turn.text if isinstance(turn.text, str) else query
            # 冷启动恢复裁决：可恢复 run 清单以文本前缀注入 leader 上下文——非终态
            # 都可能被恢复，故比 follow-up 更宽；同样只动路由到 leader 的纯文本。
            runs = _advisory_runs(team_manager, session_id)
            if _should_inject_swarmflow_advisory(swarmflow_config, query, runs):
                turn = _inject_swarmflow_context(
                    turn.with_text(query), runs, cold_start=True,
                    controller=get_background_task_controller(session_id),
                )
                query = turn.text if isinstance(turn.text, str) else query
            from jiuwenswarm.enterprise.edition import is_enterprise
            from jiuwenswarm.enterprise.team.session_live import (
                ensure_team_session_live,
                stop_team_session_live,
            )

            session_live_queue = None
            if is_enterprise() and not is_bounded_round and not is_heartbeat_request:
                session_live_queue = await ensure_team_session_live(
                    team_manager,
                    session_id,
                    _resolve_channel_id(channel_id),
                )
            from jiuwenswarm.server.runtime.agent_adapter.team_permission_recovery import (
                prepare_team_permission_recovery,
            )

            paused_permission_state = None
            try:
                paused_permission_state = await prepare_team_permission_recovery(
                    team_manager, session_id, team_name, team_spec, rid,
                )
                request_queue = await _start_team_stream_round(
                    channel_id=channel_id,
                    session_id=session_id,
                    request_id=rid,
                    team_manager=team_manager,
                    team_name=team_name,
                    team_spec=team_spec,
                    query=_deliverable(turn, query),
                    hide_dm=hide_dm,
                    debug=debug,
                    source=first_request_source,
                    exclusive_waiter=is_heartbeat_request,
                    request_queue=(
                        session_live_queue
                        if session_live_queue is not None
                        else request_queue
                    ),
                    team_leader_identity=team_leader_identity,
                    generation=generation,
                    attach_waiter=(
                        waiter_kind is not TeamWaiterKind.NONE
                        if has_execution_context
                        else True
                    ),
                    request_scoped_waiter=is_bounded_user_request,
                    run_context=run_context,
                    cross_session_marker=(
                        cross_session_marker if isinstance(cross_session_marker, dict) else None
                    ),
                    interrupt_input=interrupt_input,
                    request=request,
                    config_base=team_runtime_config,
                )
            except BaseException:
                if paused_permission_state is not None:
                    paused_permission_state.finish_recovery_start(rid, started=False)
                _remove_team_waiter(
                    team_manager,
                    session_id,
                    rid,
                    generation=generation,
                )
                if (
                    session_live_queue is not None
                    and not _has_team_stream_task(
                        team_manager,
                        session_id,
                        generation=generation,
                    )
                ):
                    await stop_team_session_live(session_id)
                team_manager.clear_pending_runtime(session_id)
                await _finish_round_submission(accepted=False)
                raise
            if paused_permission_state is not None:
                paused_permission_state.finish_recovery_start(rid, started=True)
            await startup.aclose()
            await _finish_round_submission(accepted=True)
            if smart_fallback:
                from jiuwenswarm.common.i18n import t

                content = t("team.smart_permission.mixed_fallback", language=language)
                event = {
                    "event_type": "chat.notice",
                    "notice_type": "team_smart_permission_fallback",
                    "session_id": session_id,
                    "content": content,
                    "message": content,
                }
                _persist_team_notice(channel_id, session_id, request_id=f"team-smart-fallback-{rid}",
                                     content=content, event=event)
                yield AgentResponseChunk(request_id=rid, channel_id=channel_id, payload=event, is_complete=False)
            if enterprise_create_lease is not None:
                # 流任务已经接过这次建队。预留跟着流走，这次 HTTP 结束不再释放。
                stream_kept_lease = True
                await _hold_team_create_off_loop(session_id)
            if session_live_queue is not None:
                # 提交已经进 runner。拆掉这次 HTTP 对队列的引用，
                # finally 才不会把会话等待者一起摘掉。
                request_queue = None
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

            if request_queue is None:
                yield AgentResponseChunk(
                    request_id=rid,
                    channel_id=channel_id,
                    payload={
                        "event_type": "team.input.accepted",
                        "session_id": session_id,
                    },
                    is_complete=False,
                )
                # The round is owned by the background team stream (e.g. an
                # attach waiter consumes its output). The deferred marker tells
                # the Gateway not to auto-emit is_processing=False when this
                # submit-only stream ends — that emit would flash the frontend
                # as paused until the next round event arrives.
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

        try:
            if is_bounded_round and request_queue is not None:
                cron_round_state = TeamRoundCompletion()
                async for event in _wait_for_bounded_team_round_events(
                    request_queue=request_queue,
                    round_state=cron_round_state,
                    request_id=rid,
                    channel_id=channel_id,
                    session_id=session_id,
                    require_terminal=is_design_task,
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
                # 企业版交互请求已经在上面交回短的接受结果。
                while _has_team_stream_task(
                    team_manager,
                    session_id,
                    generation=generation,
                ):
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
                        if group_input is not None and not group_input["mentions"]:
                            if isinstance(event, dict) and event.get("event_type") == "team.group_message.accepted":
                                identity = event.get("client_message_id") or event.get("message", {}).get(
                                    "client_message_id",
                                )
                                if identity == group_input["client_message_id"]:
                                    _schedule_group_auto_reply(session_id, group_input)
                                    yield _team_processing_done_chunk(
                                        rid,
                                        channel_id,
                                        session_id,
                                        original_event="team.group_message.accepted",
                                    )
                                    yield AgentResponseChunk(
                                        request_id=rid, channel_id=channel_id, payload=None, is_complete=True,
                                    )
                                    return
                        if isinstance(event, dict) and event.get("event_type") == "team.error":
                            break
                    except asyncio.TimeoutError:
                        if not _has_team_stream_task(
                            team_manager,
                            session_id,
                            generation=generation,
                        ):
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
                        agent_ref, metadata = _build_team_event_chunk_meta(event)
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=channel_id,
                            payload=event,
                            agent_ref=agent_ref,
                            metadata=metadata,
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
            event_stream_cancelled = True
            _schedule_unstarted_organization_close(session_id, recorded_organization_plan_id)
            logger.info(
                "[TeamHelpers] event stream cancelled: channel_id=%s session_id=%s request_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
                rid,
            )
            raise
        except Exception as exc:
            await _abandon_unstarted_organization_plan(session_id, recorded_organization_plan_id)
            logger.exception(
                "[TeamHelpers] event stream failed: channel_id=%s session_id=%s error=%s",
                _resolve_channel_id(channel_id),
                session_id,
                exc,
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=channel_id,
                payload={"event_type": "chat.error", "error": str(exc)},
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
            "[TeamHelpers] stream ended, cleared round markers: "
            "channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id), session_id,
        )
    except asyncio.CancelledError:
        event_stream_cancelled = True
        _schedule_unstarted_organization_close(session_id, recorded_organization_plan_id)
        raise
    finally:
        from jiuwenswarm.server.runtime.a2ui.integration import end_enterprise_a2ui

        end_enterprise_a2ui(_a2ui_turn)
        if request_queue is not None:
            _remove_team_waiter(
                team_manager,
                session_id,
                rid,
                generation=generation,
            )
            if _is_cron_request_id(rid):
                _release_cron_waiter_completion(team_manager, session_id, rid)
            if not team_manager.has_waiters(session_id):
                logger.info(
                    "[TeamHelpers] cleared waiter set: session_id=%s",
                    session_id,
                )
        if not stream_kept_lease:
            await _release_team_create_off_loop(enterprise_create_lease)
        cancelled_submitted_heartbeat = (
            event_stream_cancelled
            and is_heartbeat_request
            and round_submitted
        )
        owns_cancelled_heartbeat_round = (
            cancelled_submitted_heartbeat
            and team_manager.is_round_owner(session_id, rid)
        )
        if owns_cancelled_heartbeat_round:
            # Cancellation must stop the already submitted Runner round before
            # HeartbeatExecution releases its admission/run record.  Otherwise
            # the persistent Team stream would continue as ghost automation.
            abort_task = asyncio.create_task(
                team_manager.abort_round(session_id, rid)
            )
            await asyncio.shield(abort_task)
        elif is_bounded_round or not round_submitted:
            await _release_team_round(
                team_manager,
                session_id,
                rid,
                generation=generation,
            )
        if (
            user_admitted
            and not round_submitted
            and not team_manager.is_round_owner(session_id, rid)
        ):
            await _complete_user_submission(accepted=False)
        registered_context = _ACTIVE_ROUND_HISTORY_CONTEXT.get(session_id)
        if (
            registered_context is not None
            and registered_context.request_id == rid
            and registered_context.cross_session_marker
            == (cross_session_marker if isinstance(cross_session_marker, dict) else None)
        ):
            # Only drop the entry this request installed: a newer round may
            # have already replaced it on the persistent stream.
            _ACTIVE_ROUND_HISTORY_CONTEXT.pop(session_id, None)


def _run_lamp_active(run: WorkflowRunState) -> bool:
    """Whether ``run`` still produces output, judged at agent level.

    Run-level ``not is_terminal`` over-holds the lamp: a paused run is not
    terminal yet produces nothing, so the frontend square would spin forever.
    Only an agent actually running or awaiting a human reply keeps the lamp on.
    """
    if run.is_terminal or run.status == "paused":
        return False
    return any(
        a.status in ("running", "waiting_for_human")
        for phase in run.phases
        for a in phase.agents
    )


async def _finalize_org_bound_team_after_idle(
    *,
    session_id: str,
    team_name: str,
) -> None:
    """Pause org-bound teams after a chat stream ends so organization wakes can run.

    Org background turns (unclaimed revision/expired, parent review, ...) only
    resume leaders in ``RuntimeState.PAUSED``. Only use this fallback
    after stream exit when no terminal event was broadcast.
    """
    name = str(team_name or "").strip()
    sid = str(session_id or "").strip()
    if not name or not sid:
        return
    try:
        from openjiuwen.agent_teams.runtime.pool import RuntimeState
        from openjiuwen.core.runner.runner import GLOBAL_RUNNER

        from jiuwenswarm.agents.harness.team.team_manager import (
            _runner_team_runtime_manager,
        )

        runtime = _runner_team_runtime_manager(GLOBAL_RUNNER)
        entry = await runtime.pool.get(name)
        if entry is None or getattr(entry, "current_session_id", None) != sid:
            return
        if getattr(entry, "state", None) is RuntimeState.PAUSED:
            return
        backend = getattr(getattr(entry, "agent", None), "team_backend", None)
        if getattr(backend, "org_task_manager", None) is None:
            return
        await runtime.finalize(team_name=name, session_id=sid)
    except Exception:
        logger.exception(
            "[TeamHelpers] finalize org-bound team after idle failed "
            "session_id=%s team_name=%s",
            sid,
            name,
        )


_TEAM_RESUME_TOTAL_TIMEOUT_SECONDS = 120.0


def _is_team_recovered_chunk(chunk: Any) -> bool:
    """Whether a raw runner chunk is the team.recovered interact gate.

    The marker is enqueued at the tail of the leader's coordination start
    (session state restored, bus subscribed, paused round resumed); reading
    it means an interact can be submitted safely. Kept local instead of
    importing the core helper so older installed openjiuwen versions do not
    break at import time.
    """
    payload = getattr(chunk, "payload", None)
    return isinstance(payload, dict) and payload.get("event_type") == "team.recovered"


@dataclass(slots=True)
class _TeamLeaderRoundUsage:
    """Pair a leader's observed model-call counters and context by Core call ID."""

    request_id: str = ""
    reported: bool = False
    contexts: dict[str, dict[str, Any]] = field(default_factory=dict)
    counters: dict[str, tuple[int, ...]] = field(default_factory=dict)

    def _reset(self, request_id: str) -> None:
        self.request_id = request_id
        self.reported = False
        self.contexts.clear()
        self.counters.clear()

    def observe(
        self,
        chunk: Any,
        parsed: dict[str, Any] | None,
        *,
        session_id: str,
        request_id: str,
        leader_name: str | None,
    ) -> None:
        if not request_id:
            return
        if request_id != self.request_id:
            self._reset(request_id)
        if self.reported or not leader_name:
            return
        role = getattr(chunk, "role", None)
        role_value = getattr(role, "value", role)
        if str(role_value).strip().lower() != TeamRole.LEADER.value:
            return
        if getattr(chunk, "source_member", None) not in (None, "", leader_name):
            return
        if parsed is not None and parsed.get("event_type") == "context.usage":
            self._observe_context(parsed, session_id, leader_name)
        elif getattr(chunk, "type", None) == "llm_call_end":
            payload = getattr(chunk, "payload", None)
            usage = payload.get(TEAM_LEADER_MODEL_USAGE_FIELD) if isinstance(payload, dict) else None
            if isinstance(usage, dict):
                call_id = usage.get("request_id")
                counts = tuple(usage.get(name) for name in MODEL_USAGE_COUNTERS)
                if isinstance(call_id, str) and call_id.strip() and all(
                    type(count) is int and count >= 0 for count in counts
                ):
                    self.counters.setdefault(call_id, counts)

    def _observe_context(self, context: dict[str, Any], session_id: str, leader_name: str) -> None:
        if context.get("phase") != "post_call" or context.get("session_id") != session_id:
            return
        if context.get("product_session_id") not in (None, "", session_id):
            return
        depth = context.get("depth", 0)
        if context.get("member_name") not in (None, "", leader_name) or type(depth) is not int or depth != 0:
            return
        child_fields = ("parent_invocation_id", "delegation_id", "subagent_id")
        if any(map(context.get, child_fields)) or context.get("mode") == "subagent":
            return
        call_id = context.get("request_id")
        if not isinstance(context.get("context_window"), dict) or not isinstance(call_id, str) or not call_id.strip():
            return
        self.contexts[call_id] = {**context, "role": TeamRole.LEADER.value}

    def finish(self, session_id: str, request_id: str) -> None:
        if not request_id:
            logger.warning("[TeamHelpers] cannot finish leader usage without a round request ID: %s", session_id)
            return
        if request_id != self.request_id:
            self._reset(request_id)
            return
        if self.reported:
            return
        paired = [
            (context, self.counters[call_id])
            for call_id, context in self.contexts.items() if call_id in self.counters
        ]
        self.contexts.clear()
        self.counters.clear()
        if not paired:
            return
        self.reported = True
        latest_context = paired[-1][0]
        input_tokens, output_tokens, total_tokens, cache_tokens = (
            sum(column) for column in zip(*(counts for _, counts in paired), strict=True)
        )
        window = latest_context["context_window"]
        limit = window.get("limit_tokens")
        rate = normalize_occupancy_rate(window.get("occupancy_rate"))
        model = latest_context.get("model")
        notify_context_usage(
            ContextUsageUpdate(
                session_id=session_id,
                request_id=request_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
                cache_tokens=cache_tokens,
                context_window_tokens=limit if type(limit) is int and limit > 0 else None,
                usage_percent=rate * 100 if rate is not None else None,
                model=model if isinstance(model, str) else None,
            ),
            context_usage=latest_context,
            team_leader=True,
        )


async def _wait_for_approval_owner(team_name: str, session_id: str, answer: Any, deadline: float) -> bool:
    """A recovered leader can report ready before the teammate restores its interrupt."""
    params = getattr(_TEAM_STREAM_REQUEST.get(), "params", None) or {}
    if not await asyncio.to_thread(_pending_team_answer, session_id, params):
        return True
    from openjiuwen.core.runner.runner import GLOBAL_RUNNER

    from jiuwenswarm.agents.harness.team.team_manager import (
        _runner_team_runtime_manager,
    )

    pool = _runner_team_runtime_manager(GLOBAL_RUNNER).pool
    while time.monotonic() < deadline:
        team = await pool.get(team_name)
        if team is None or team.current_session_id != session_id:
            return False
        leader = team.agent
        if leader.owns_pending_interrupt_answer(answer):
            return True
        # A restored checkpoint can already match while the teammate is still
        # RESTARTING. Dispatch only after the member has published READY.
        for handle in leader.spawn_manager.spawned_handles.values():
            agent = handle.agent_ref
            if agent and agent.coordination.is_running and agent.owns_pending_interrupt_answer(answer):
                return True
        await asyncio.sleep(0.1)
    return False


async def _consume_stream_with_query(
    channel_id: str | None,
    session_id: str,
    team_spec: Any,
    initial_query: Any,
    *,
    round_id: int,
    envs: dict[str, Any] | None = None,
    team_leader_identity: dict[str, Any] | None = None,
    generation: int | None = None,
    run_context: object | None = None,
    round_request_id: str | None = None,
    cross_session_marker: dict[str, Any] | None = None,
    interrupt_input: Any | None = None,
    config_base: dict[str, Any] | None = None,
    recovery_token: str | None = None,
    resume_only: bool = False,
    permission_selection: dict[str, Any] | None = None,
    silent: bool = False,
    startup_future: asyncio.Future | None = None,
    report_recovery_activity: Callable[[bool], None] | None = None,
) -> None:
    """Consume the team stream in the background and broadcast parsed events."""
    _envs = envs or {}
    silent_pending = bool(silent)
    silent_ready = False
    hide_dm: bool = bool(_envs.get("hide_dm", False))
    received_chunks = 0
    team_manager = get_team_manager(channel_id)
    smart_state = _team_smart_state_from_spec(team_spec)
    first_model_output_at: float | None = None
    emitted_ask_user_request_ids: set[str] = set()
    emitted_goal_limit_notices: set[str] = set()
    leader_goal_active = False
    goal_waiting_for_grant: str | None = None
    goal_extension_running = False
    terminal_broadcasted = False
    # Owned teardown hold taken when team.completed announces this stream is
    # ending; released in the finally after this producer finished cleanup.
    # The generator-local flag keeps begin/end strictly paired, so no other
    # holder's depth level is ever released by this stream.
    completed_teardown_hold = False
    # Members already announced to clients on this stream, so a roster refresh
    # only emits what is new. See _announce_team_roster.
    announced_members: set[str] = set()
    roster_team_name = str(getattr(team_spec, "team_name", "") or "")
    npc_team = (getattr(team_spec, "metadata", None) or {}).get("app_role_team") is True
    npc_titles = {
        member.member_name: member.display_name for member in team_spec.predefined_members
    } if npc_team else {}
    npc_expected_speakers = {team_spec.leader.member_name, *npc_titles} if npc_team else set()
    npc_spoken: set[str] = set()
    npc_turn_id = str(round_request_id or "")
    leader_name = getattr(getattr(team_spec, "leader", None), "member_name", None)
    leader_usage = _TeamLeaderRoundUsage()
    leader_segment_id: str | None = None
    lg: TeamStreamLogger | None = None
    stream_cancelled = False
    recovery_busy = False
    # History writer for frames that no waiter receives: the durable pipeline
    # on the waiter side only sees delivered events, so the producer persists
    # the rest itself.  Starts as the round that cold-started this stream and
    # rotates when a newer round takes over the output.
    writer: _UnattendedTeamRoundHistoryWriter | None = _UnattendedTeamRoundHistoryWriter(
        channel_id=channel_id,
        session_id=session_id,
        request_id=str(round_request_id or ""),
        cross_session_marker=(
            cross_session_marker if isinstance(cross_session_marker, dict) else None
        ),
    )

    async def _observe_recovery(event: dict[str, Any]) -> None:
        if recovery_token is None:
            return
        from jiuwenswarm.server.runtime.team_recovery import observe

        try:
            changed = await asyncio.to_thread(observe, session_id, recovery_token, event)
            if changed:
                await publish_team_recovery(session_id, {"recipe": {"channel_id": channel_id}})
        except Exception:
            logger.exception("[TeamRecovery] observation failed session=%s", session_id)

    def _finish_silent_startup(exc: BaseException | None = None) -> None:
        nonlocal silent_pending, silent_ready
        if not silent_pending:
            return
        silent_pending = False
        silent_ready = exc is None
        if startup_future is not None and not startup_future.done():
            if exc is None:
                startup_future.set_result(None)
            else:
                startup_future.set_exception(exc)

    async def _deliver(event: dict[str, Any]) -> None:
        """Broadcast one event and persist it when no waiter received it."""
        nonlocal writer, npc_turn_id, leader_segment_id, recovery_busy, goal_extension_running
        if silent and not silent_ready:
            return
        context = _ACTIVE_ROUND_HISTORY_CONTEXT.get(session_id)
        round_terminal = (
            event.get("event_type") == "chat.processing_status"
            and event.get("is_processing") is False and event.get("is_complete") is True
        )
        if report_recovery_activity is not None:
            if round_terminal:
                if not team_manager.is_leader_goal_active(session_id):
                    report_recovery_activity(False)
            elif event.get("role") == TeamRole.LEADER.value and event.get("event_type") in {
                "chat.llm_call_start", "chat.tool_call", "chat.delta",
            }:
                report_recovery_activity(True)
        if round_terminal:
            try:
                leader_usage.finish(session_id, context.request_id if context is not None else "")
            except Exception:
                logger.warning("[TeamHelpers] leader round usage unavailable", exc_info=True)
        if npc_team and event.get("event_type") in {"chat.final", "chat.processing_status"}:
            turn_id = context.request_id if context is not None else npc_turn_id
            if turn_id != npc_turn_id:
                npc_turn_id = turn_id
                npc_spoken.clear()
            if npc_turn_id:
                event["turn_request_id"] = npc_turn_id
            speaker = event.get("member_name")
            if event["event_type"] == "chat.final" and event.get("content") and speaker in npc_expected_speakers:
                npc_spoken.add(speaker)
            if event.get("is_processing") is False:
                event["npc_missing_members"] = sorted(npc_expected_speakers - npc_spoken)
        kind = event.get("event_type")
        web_question = channel_id == "web" and kind == "chat.ask_user_question"
        if (web_question and event.get("source") == "permission_interrupt"
                and event.get("kind") == "skill_authorization"):
            from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.adapter import (
                publish_team_skill_card,
            )

            try:
                await asyncio.to_thread(publish_team_skill_card, session_id, event)
            except Exception:
                logger.warning("[TeamHelpers] skill approval snapshot unavailable", exc_info=True)
        activity = kind == "chat.tool_call" or (kind == "chat.delta" and not recovery_busy)
        boundary = kind in {"chat.ask_user_question", "chat.error"}
        host_event = (
            event.get("role") != TeamRole.TEAMMATE.value or event.get("source") == "permission_interrupt"
        )
        recovery_event = activity or boundary
        if recovery_token is not None and recovery_event and host_event:
            await _observe_recovery(event)
            recovery_busy = activity
        if not npc_team and event.get("role") == TeamRole.LEADER.value:
            leader_event_type = event.get("event_type")
            is_text_event = leader_event_type in {"chat.delta", "chat.final"}
            is_segment_final = event.get("final_mode") in {None, FINAL_MODE_PATCH_SEGMENT}
            has_segment_text = bool(event.get("content") or leader_segment_id)
            if is_text_event and is_segment_final and has_segment_text:
                leader_segment_id = leader_segment_id or uuid4().hex
                event["team_output_segment_id"] = leader_segment_id
            segment_id = event.get("team_output_segment_id")
            if segment_id:
                # E2A text deltas carry the output phase; full events carry the segment ID.
                wire_key = "output_phase_id" if leader_event_type == "chat.delta" else "segment_id"
                event[wire_key] = f"team-leader-segment-{segment_id}"
            if leader_event_type in _UNATTENDED_BOUNDARY_EVENT_TYPES or leader_event_type in {
                "chat.final", "chat.llm_call_start", "chat.input_received",
            }:
                leader_segment_id = None
        if (
            event.get("event_type") == "chat.processing_status"
            and event.get("is_processing") is False
        ):
            leader_segment_id = None
        if event.get("event_type") == "chat.final" or (
            event.get("event_type") == "chat.processing_status"
            and event.get("is_processing") is False
        ):
            try:
                from jiuwenswarm.server.runtime.session.session_token_usage import (
                    get_session_token_usage,
                )

                usage = await asyncio.to_thread(get_session_token_usage, session_id)
                if usage["revision"] > 0:
                    event = {**event, "session_usage": usage}
            except Exception:
                logger.warning("[TeamHelpers] cumulative session usage unavailable", exc_info=True)
        delivered = await _broadcast_event(channel_id, session_id, event)
        if round_terminal and goal_extension_running:
            team_manager.report_round_state(session_id, generation, running=False)
            goal_extension_running = False
        if writer is None:
            return
        if _TEAM_PERMISSION_CARD in event:
            event = {k: v for k, v in event.items() if k != _TEAM_PERMISSION_CARD}
        try:
            if delivered:
                await writer.handover(event)
                return
            if (
                context is not None
                and writer.request_id != context.request_id
            ):
                # A newer round now owns the output on this persistent stream:
                # flush the previous writer's buffers and rotate the identity so
                # the records stay attributed to the round that produced them.
                await writer.flush_pending_final()
                await writer.flush_pending_reasoning()
                writer = _UnattendedTeamRoundHistoryWriter(
                    channel_id=channel_id,
                    session_id=session_id,
                    request_id=context.request_id,
                    cross_session_marker=context.cross_session_marker,
                )
            await writer.observe(event)
        except Exception:
            # History persistence must never break event delivery; the
            # durable pipeline isolates its write failures the same way.
            logger.warning(
                "[TeamHelpers] unattended history persist failed: session_id=%s",
                session_id,
                exc_info=True,
            )

    hold_refresh_task: asyncio.Task | None = None
    try:
        hold_refresh_task = asyncio.create_task(
            _refresh_team_create_hold(session_id),
            name="team-create-hold-refresh",
        )
        logger.info(
            "[TeamHelpers] stream started: source=stream_started is_processing=True "
            "channel_id=%s session_id=%s round_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
            round_id,
        )
        # Broadcast a round-start signal so the frontend can mark the
        # current conversation turn as "processing" before any chunks
        # arrive.  Pairs with ``chat.processing_status(is_complete=True)`` on completion.
        await _deliver(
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
        from jiuwenswarm.enterprise.config.effective.apply_advanced_config import (
            resolve_runtime_config_for_advanced_switches,
        )
        from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_runtime import (
            get_kv_cache_runtime,
        )

        kv_config = (
            config_base
            if isinstance(config_base, dict)
            else resolve_runtime_config_for_advanced_switches()
        )
        team_session = create_agent_team_session(
            session_id=session_id,
            kv_cache_runtime=get_kv_cache_runtime(kv_config),
        )
        # Interrupt-resume wait state: the no-input runtime stream is driven
        # with a frame budget and an overall budget until the team.recovered
        # marker is read, then the interrupt answer is submitted once via
        # interact and the same loop keeps forwarding frames.
        resume_pending = interrupt_input is not None
        resume_deadline: float = (
            (time.monotonic() + _TEAM_RESUME_TOTAL_TIMEOUT_SECONDS) if resume_pending else 0.0
        )

        async def _fail_resume_wait(error_msg: str) -> None:
            """Report a failed interrupt-resume wait to the frontend."""
            nonlocal terminal_broadcasted
            logger.warning(
                "[TeamHelpers] interrupt resume wait failed: source=resume_wait_failed is_processing=False "
                "channel_id=%s session_id=%s error=%s",
                _resolve_channel_id(channel_id),
                session_id,
                error_msg,
            )
            await _deliver(
                {
                    "event_type": "chat.error",
                    "error": error_msg,
                    "session_id": session_id,
                    "rid": round_id,
                },
            )
            await _deliver(
                {
                    "event_type": "chat.processing_status",
                    "session_id": session_id,
                    "rid": round_id,
                    "is_processing": False,
                    "is_complete": True,
                },
            )
            terminal_broadcasted = True

        async def _close_resume_stream() -> None:
            """Close the runner stream after a failed resume wait."""
            try:
                await runner_stream.aclose()
            except Exception:
                logger.debug(
                    "[TeamHelpers] closing runner stream after resume failure failed: "
                    "session_id=%s",
                    session_id,
                )

        if resume_only and recovery_token is not None:
            from jiuwenswarm.server.runtime.team_recovery import begin

            await asyncio.to_thread(begin, session_id, {}, token=recovery_token)
        if interrupt_input is not None or resume_only:
            runner_stream = Runner.start_agent_team_streaming(
                agent_team=team_spec,
                session=team_session,
                envs=envs,
                stream_logger=lg,
                background_task_controller=get_background_task_controller(session_id),
                run_context=run_context,
            )
        elif run_context is None:
            runner_stream = Runner.run_agent_team_streaming(
                agent_team=team_spec,
                inputs={"query": initial_query},
                session=team_session,
                envs=envs,
                stream_logger=lg,
                background_task_controller=get_background_task_controller(session_id),
            )
        else:
            runner_stream = Runner.run_agent_team_streaming(
                agent_team=team_spec,
                inputs={"query": initial_query},
                session=team_session,
                envs=envs,
                stream_logger=lg,
                background_task_controller=get_background_task_controller(session_id),
                run_context=run_context,
            )
        while True:
            if resume_pending:
                # Interrupt-resume wait: no frame may arrive later than the
                # frame budget after the previous one, and the whole wait for
                # team.recovered may not exceed the total budget.
                remaining = resume_deadline - time.monotonic()
                if remaining <= 0:
                    await _fail_resume_wait("Team recovery timed out before the runtime was ready")
                    await _close_resume_stream()
                    break
                try:
                    # Keep iteration in this task: wait_for would split the
                    # execution-subject contextvar scope across tasks.
                    async with asyncio.timeout(remaining):
                        chunk = await anext(runner_stream)
                except asyncio.TimeoutError:
                    await _fail_resume_wait("Team recovery timed out before the runtime was ready")
                    await _close_resume_stream()
                    break
                except StopAsyncIteration:
                    await _fail_resume_wait("Team stream ended before the runtime was recovered")
                    break
            else:
                try:
                    chunk = await anext(runner_stream)
                except StopAsyncIteration:
                    if smart_state is not None:
                        smart_state.observe_stream_exhausted()
                    break
            received_chunks += 1
            if recovery_token is not None and _is_team_recovered_chunk(chunk):
                await _observe_recovery({"event_type": "team.recovered"})
            if resume_pending and _is_team_recovered_chunk(chunk):
                # The leader runtime is fully live; submit the interrupt
                # answer once. A rejected delivery is reported to the
                # frontend but the stream keeps running -- the runtime is
                # recovered either way and may re-ask on its own.
                resume_pending = False
                ready = await _wait_for_approval_owner(
                    team_spec.team_name, session_id, interrupt_input, resume_deadline,
                )
                result = None
                if ready:
                    result = await Runner.interact_agent_team(
                        interrupt_input,
                        team_name=team_spec.team_name,
                        session_id=session_id,
                        run_context=run_context,
                    )
                if not result:
                    # Busy and unavailable mean this answer was not admitted.
                    # The runtime does not re-ask, so the frontend must see a
                    # terminal error and keep the card retryable.
                    reason = str(getattr(result, "reason", None) or "interrupt_resume_rejected")
                    logger.warning(
                        "[TeamHelpers] interrupt resume interact rejected: "
                        "original_event=team.recovered is_processing=False "
                        "channel_id=%s session_id=%s reason=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        reason,
                    )
                    await _deliver(
                        {
                            "event_type": "chat.error",
                            "error": "Failed to resume the pending question",
                            "reason": reason,
                            "session_id": session_id,
                            "rid": round_id,
                        },
                    )
                    await _deliver(
                        {
                            "event_type": "chat.processing_status",
                            "session_id": session_id,
                            "rid": round_id,
                            "is_processing": False,
                            "is_complete": True,
                        },
                    )
                    terminal_broadcasted = True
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
            # Optional: filter out non-leader frames so the frontend only sees
            # leader output. Parse first: a teammate permission card is the
            # one non-leader frame that must still reach the user. Leader
            # control events stay because _is_leader_output returns True.
            # NPC Team sessions need every member's final speech, so they skip
            # the teammate filter entirely.
            parsed = await run_stream_parser(
                parse_stream_chunk, chunk, projection_parent_session_id=session_id,
            )
            if getattr(chunk, "type", None) in ("context.usage", "llm_call_end"):
                context = _ACTIVE_ROUND_HISTORY_CONTEXT.get(session_id)
                leader_usage.observe(
                    chunk, parsed, session_id=session_id, leader_name=leader_name,
                    request_id=context.request_id if context is not None else "",
                )
                if parsed is not None:
                    parsed.pop(TEAM_LEADER_MODEL_USAGE_FIELD, None)
            hide_teammate = (
                _team_hide_teammate_enabled()
                and not is_leader
                and not _is_teammate_permission_card(parsed)
            )
            if not npc_team and hide_teammate:
                continue
            if parsed is not None:
                if (
                    parsed.get("event_type") == "chat.error"
                    and parsed.get("code") == "SWARMFLOW_SESSION_BUDGET_EXHAUSTED"
                ):
                    # 预算耗尽的 chat.error 只在会话里没有 swarmflow run 时才发；
                    # 有 run（无论运行中还是已终态）时，预算耗尽由 run 自身的终态体现，
                    # 丢弃这条，避免它提前触发 is_processing=false。
                    tm = get_team_manager(channel_id)
                    wf_handler = tm.get_workflow_handler(session_id)
                    if wf_handler is not None and wf_handler.get_run_states():
                        logger.info(
                            "[TeamHelpers] budget-exhausted chat.error ignored "
                            "(swarmflow run present): channel_id=%s session_id=%s",
                            _resolve_channel_id(channel_id),
                            session_id,
                        )
                        continue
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
                # Preserve foreground Team reasoning visibility. Expert streams
                # use their own organization relay and conversation runtime.
                if not is_leader and parsed.get("event_type") == "chat.reasoning":
                    continue
                if smart_state is not None:
                    await smart_state.flush_retired()
                    if _is_teammate_permission_card(parsed) and (
                        team_manager.get_smart_permission_session(session_id) is not smart_state
                        or not _project_team_smart_permission(
                            parsed, team_manager, session_id,
                            role="leader" if is_leader else "teammate",
                            member_name=str(getattr(chunk, "source_member", "") or ""),
                        )
                    ):
                        logger.debug("[TeamHelpers] dropped stale smart Team permission frame: %s", session_id)
                        continue
                if _is_duplicate_ask_user_question(parsed, emitted_ask_user_request_ids):
                    continue
                # Teammate questions stay off the frontend, except the user
                # permission card, which keeps the member identity.
                if (
                    not is_leader
                    and parsed.get("event_type") == "chat.ask_user_question"
                    and parsed.get("source") != "permission_interrupt"
                ):
                    continue
                parsed["rid"] = round_id
                # 标注来源 team，让前端能把这一帧分流到对应 team 的对话视图。
                # 放在 role 标记之前：_enrich_teammate_event 会覆盖 member_name，
                # 但不动 team_name，顺序上只是先钉住归属再补身份。
                parsed = _tag_team_output_origin(parsed, roster_team_name)
                if is_teammate:
                    parsed = _enrich_teammate_event(parsed, chunk)
                elif is_leader:
                    # 标记 role=leader，使 _build_logical_targets() 走 godview 兜底
                    # （leader 不在 _ROLE_FANOUT 中，落到 [godview]）。
                    parsed["role"] = TeamRole.LEADER.value
                    if leader_segment_id and parsed.get("event_type") == "chat.llm_call_start":
                        # Close the previous text before the new call's output arrives.
                        parsed["team_output_segment_id"] = leader_segment_id
                parsed = _truncate_team_tool_result_event(parsed)
                parsed = _attach_team_leader_identity(parsed, team_leader_identity)
                if is_leader and _is_successful_exit_plan_result(parsed):
                    try:
                        normal_mode = await asyncio.to_thread(_sync_team_plan_exit, session_id)
                    except Exception:
                        logger.warning("[TeamHelpers] Team plan exit sync failed: %s", session_id, exc_info=True)
                    else:
                        if normal_mode is not None:
                            await _deliver({
                                "event_type": PLAN_MODE_EXITED_EVENT_TYPE,
                                "session_id": session_id,
                                "mode": normal_mode,
                            })
                if parsed.get("event_type") == "team.runtime_ready":
                    ready_team_name = str(parsed.get("team_name") or team_spec.team_name)
                    activation_kind = str(parsed.get("activation_kind") or "").strip()
                    sync_team_identity_metadata(
                        channel_id=channel_id,
                        session_id=session_id,
                        ready_team_name=ready_team_name,
                        activation_kind=activation_kind,
                        team_leader_identity=team_leader_identity,
                    )
                    tm = get_team_manager(channel_id)
                    tm.commit_runtime_ready(session_id, ready_team_name)
                    from jiuwenswarm.server.runtime.group_service import (
                        read_group, resolve_group_backend, sync_group_roster,
                    )

                    if not silent_pending:
                        group = read_group(session_id)
                        if group is not None:
                            backend = await resolve_group_backend(group)
                            if backend is not None:
                                await sync_group_roster(group, backend)
                                try:
                                    from jiuwenswarm.server.runtime.group_auto_reply import recover_group

                                    # Notifications decided while this runtime was away are delivered now.
                                    await recover_group(session_id)
                                except Exception:
                                    logger.warning(
                                        "[TeamHelpers] group auto reply recovery failed session_id=%s",
                                        session_id, exc_info=True,
                                    )
                    await tm.attach_distributed_hooks_for_runner_runtime(
                        team_name=ready_team_name,
                        session_id=session_id,
                        channel_id=channel_id,
                    )
                    if (channel_id == "web" and permission_selection is not None
                            and permission_selection.get("bound_team_name") == ready_team_name):
                        parsed["permission_selection"] = dict(permission_selection)
                    await ensure_monitor_handlers_for_active_runtime(
                        channel_id,
                        session_id,
                        ready_team_name,
                        hide_dm=hide_dm,
                        enable_swarmflow=bool(getattr(team_spec, "enable_swarmflow", False)),
                    )
                    if (
                        not silent_pending
                        and activation_kind in {"cold_recover", "new_team_in_session"}
                    ):
                        await _broadcast_cold_recovered_task_freeze(channel_id, session_id, ready_team_name)
                    ensure_team_evolution_watcher(
                        channel_id,
                        session_id,
                        source="runtime_ready",
                    )
                    await _apply_enterprise_runtime_ready_hooks(
                        channel_id=channel_id,
                        session_id=session_id,
                        runtime_team_name=ready_team_name,
                        parsed=parsed,
                        request=_TEAM_STREAM_REQUEST.get(),
                    )
                    # A resumed team brings its whole roster back with it and
                    # emits no member event for anyone who is merely persisted,
                    # so announce here as well as after the roster tools.
                    roster_team_name = ready_team_name
                    if not silent_pending:
                        await _announce_team_roster(
                            channel_id,
                            session_id,
                            roster_team_name,
                            announced_members,
                        )
                    if silent_pending:
                        # runtime_ready fires before stream_runtime starts the
                        # leader harness; keep waiting for team.recovered.
                        continue
                elif parsed.get("event_type") == "team.recovered":
                    if silent_pending:
                        # team.recovered is emitted at the tail of
                        # CoordinationKernel.start(), after the leader harness
                        # has started and bound its native session.
                        _finish_silent_startup()
                        continue
                elif parsed.get("event_type") == "team.interact.failed":
                    reason = str(parsed.get("reason") or "").strip()
                    error_fields = _interact_chat_error_fields(reason)
                    logger.warning(
                        "[TeamHelpers] initial team interact failed: "
                        "original_event=team.interact.failed is_processing=False "
                        "channel_id=%s session_id=%s reason=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        reason,
                    )
                    await _deliver(
                        {
                            "event_type": "chat.error",
                            **error_fields,
                            "session_id": session_id,
                            "rid": round_id,
                        },
                    )
                    await _deliver(
                        {
                            "event_type": "chat.processing_status",
                            "session_id": session_id,
                            "rid": round_id,
                            "is_processing": False,
                            "is_complete": True,
                        },
                    )
                    terminal_broadcasted = True
                    continue
                elif parsed.get("event_type") == "goal.updated":
                    goal = parsed.get("goal")
                    leader_goal_active = isinstance(goal, dict) and goal.get("status") == "active"
                    if isinstance(goal, dict) and goal.get("status") == "completed":
                        await _persist_goal_completed_card(channel_id, session_id, goal)
                    await _deliver({**parsed, "session_id": session_id})
                    if leader_goal_active:
                        if report_recovery_activity is not None:
                            report_recovery_activity(True)
                            terminal_broadcasted = False
                        elif goal_waiting_for_grant is not None and goal.get("goal_id") == goal_waiting_for_grant:
                            terminal_broadcasted = False
                            team_manager.report_round_state(session_id, generation, running=True)
                            goal_extension_running = True
                        goal_waiting_for_grant = None
                    continue
                elif parsed.get("event_type") == "team.goal.blocked":
                    # Core keeps the resident stream open for later user input.
                    # End this request's processing state without completing its tasks.
                    goal = parsed.get("goal") or {}
                    reached_attempt_limit = goal.get("last_stop_reason") == "attempt_limit_exhausted"
                    if reached_attempt_limit:
                        notice_id = f"goal-limit-{goal['goal_id']}-{goal.get('effective_max_attempts')}"
                        if notice_id in emitted_goal_limit_notices:
                            continue
                    fallback = (
                        "The leader goal is blocked. Add input to continue."
                        if str(getattr(team_spec, "language", "cn")) == "en"
                        else "领导目标已阻塞，请补充输入后继续。"
                    )
                    # Same convergence backstop as the idle close-up (#7297):
                    # replay the persisted execution states before the round
                    # terminal so members do not end on a stale running value.
                    await _broadcast_member_execution_snapshot(
                        channel_id,
                        session_id,
                        roster_team_name,
                    )
                    reason = "team.goal.blocked"
                    if reached_attempt_limit:
                        goal_waiting_for_grant = goal["goal_id"]
                        leader_goal_active = False
                        reason = "team.goal.attempt_limit_exhausted"
                        leader = team_manager.get_team_agent(session_id)
                        notice = await _goal_attempt_limit_notice(
                            goal, session_id, _resolve_team_notice_language(_TEAM_STREAM_REQUEST.get()),
                            leader.task_manager if leader is not None else None,
                        )
                        emitted_goal_limit_notices.add(notice["message_id"])
                        await _persist_goal_attempt_limit_notice(channel_id, session_id, notice)
                        if recovery_token is not None:
                            await _observe_recovery({"event_type": "team.idle"})
                        await _broadcast_event(channel_id, session_id, notice)
                    else:
                        await _deliver({
                            "event_type": "chat.error",
                            "error": str(parsed.get("reason") or fallback),
                            "code": "TEAM_GOAL_BLOCKED",
                            "session_id": session_id,
                            "rid": round_id,
                        })
                    await _deliver(_quiet_round_status_payload(session_id, round_id, reason=reason))
                    terminal_broadcasted = True
                    continue
                elif parsed.get("event_type") == "team.completed":
                    recovery_busy = False
                    if recovery_token is not None:
                        await _observe_recovery(parsed)
                    # Team completed this round — broadcast a single
                    # round-complete signal that also carries team stats.
                    logger.info(
                        "[TeamHelpers] team is completed: original_event=team.completed is_processing=False "
                        "channel_id=%s session_id=%s member_count=%s request_id=%s round_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        parsed.get("member_count"),
                        round_request_id,
                        round_id,
                    )
                    # team.completed ends this stream: the leader has stopped
                    # and Core closes the interact gate only after finalize,
                    # so follow-ups delivered now can only hit the dead
                    # leader. Hold new input until this producer's finally
                    # finished cleanup (team.idle deliberately does NOT take
                    # this hold: its stream stays open for the next message
                    # to wake).
                    if not completed_teardown_hold:
                        begin_hold = getattr(
                            get_team_manager(channel_id), "begin_request_stop", None
                        )
                        if callable(begin_hold):
                            begin_hold(session_id)
                            completed_teardown_hold = True
                    # Same convergence backstop as the idle close-up (#7297):
                    # replay the persisted execution states before the round
                    # terminal so the leader does not end on a stale running
                    # value when completion outran the convergence frames.
                    await _broadcast_member_execution_snapshot(
                        channel_id,
                        session_id,
                        roster_team_name,
                    )
                    await _deliver(
                        _quiet_round_status_payload(
                            session_id,
                            round_id,
                            member_count=parsed.get("member_count"),
                            task_count=parsed.get("task_count"),
                        ),
                    )
                    terminal_broadcasted = True
                    # Runner pauses the team after stream exit. Pausing here lets an
                    # organization wake reuse the leader before its queue is cleared.
                    continue
                elif parsed.get("event_type") == "team.idle":
                    # The member snapshot can be quiet between automatic Goal rounds.
                    goal_active = getattr(team_manager, "is_leader_goal_active", None)
                    if leader_goal_active or (callable(goal_active) and goal_active(session_id)):
                        continue
                    # A swarmflow workflow may still be running while the leader
                    # is idle; do not end the round until it reaches terminal.
                    tm = get_team_manager(channel_id)
                    idle_stream_id = parsed.get("stream_id")
                    idle_epoch = parsed.get("activity_epoch")
                    if not isinstance(idle_stream_id, str) or not idle_stream_id:
                        idle_stream_id = None
                    if not isinstance(idle_epoch, int):
                        idle_epoch = None
                    is_stale_idle = getattr(tm, "is_stale_idle_epoch", None)
                    if callable(is_stale_idle) and is_stale_idle(
                        session_id,
                        idle_stream_id,
                        idle_epoch,
                    ):
                        logger.info(
                            "[TeamHelpers] team idle ignored (stale activity epoch): "
                            "channel_id=%s session_id=%s stream_id=%s idle_epoch=%s",
                            _resolve_channel_id(channel_id),
                            session_id,
                            idle_stream_id,
                            idle_epoch,
                        )
                        continue
                    wf_handler = tm.get_workflow_handler(session_id)
                    if wf_handler is not None and any(
                        _run_lamp_active(run) for run in wf_handler.get_run_states().values()
                    ):
                        logger.info(
                            "[TeamHelpers] team idle ignored (workflow still running): "
                            "channel_id=%s session_id=%s",
                            _resolve_channel_id(channel_id),
                            session_id,
                        )
                        # Park the marker: a later pause/stop that drains the
                        # active set must be able to release it (see
                        # _consume_workflow_events).
                        tm.hold_idle(
                            session_id,
                            {"rid": round_id, "member_count": parsed.get("member_count")},
                        )
                        continue
                    tm.pop_held_idle(session_id)
                    _capture_idle_release = getattr(
                        tm, "capture_idle_release_candidate", None
                    )
                    idle_release_candidate = (
                        _capture_idle_release(session_id)
                        if callable(_capture_idle_release)
                        else None
                    )
                    recovery_busy = False
                    if recovery_token is not None:
                        await _observe_recovery(parsed)
                    # Every member has been at rest for the framework's debounce
                    # window: nothing is producing output any more, even though
                    # the leader stream deliberately stays open in case the team
                    # gets woken again. Clients should stop showing the round as
                    # running, so this is reported exactly like team.completed —
                    # the difference (stream still open) is invisible to them,
                    # and later output re-opens the running state on its own.
                    logger.info(
                        "[TeamHelpers] team went idle: original_event=team.idle is_processing=False "
                        "channel_id=%s session_id=%s member_count=%s request_id=%s round_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        parsed.get("member_count"),
                        round_request_id,
                        round_id,
                    )
                    # Member execution convergence backstop (#7297): the
                    # round terminal may have been delivered before the
                    # per-member execution_changed convergence frames. The
                    # close-up frame below is what clients treat as the end
                    # of the round; replay the converged execution states
                    # from the database (leader included) BEFORE it so
                    # consumers tracking the migration sequence settle on
                    # idle at round close. Kept lightweight on this hot
                    # close-up path; the full state snapshot stays in the
                    # stream's finally fallback for terminal-less exits.
                    await _broadcast_member_execution_snapshot(
                        channel_id,
                        session_id,
                        roster_team_name,
                    )
                    if callable(is_stale_idle) and is_stale_idle(
                        session_id,
                        idle_stream_id,
                        idle_epoch,
                    ):
                        logger.info(
                            "[TeamHelpers] team idle ignored after snapshot (stale activity epoch): "
                            "channel_id=%s session_id=%s stream_id=%s idle_epoch=%s",
                            _resolve_channel_id(channel_id),
                            session_id,
                            idle_stream_id,
                            idle_epoch,
                        )
                        continue
                    record_idle = getattr(tm, "record_idle_epoch", None)
                    if callable(record_idle):
                        record_idle(session_id, idle_stream_id, idle_epoch)
                    # Attribute the close-up to the round that owns it: the
                    # synthesized terminal carries the same field and the
                    # TeamManager compares ownership to drop stale close-ups
                    # (#7303). A session whose last finalized round is unknown
                    # (cold-start mailbox rounds) stays unattributed so the
                    # guard keeps the legacy behavior. The team manager handle
                    # is not guaranteed to be the full class here (test
                    # doubles, older co-resident versions) — the same
                    # defensive lookup the begin_request_stop call above uses.
                    last_terminal = getattr(tm, "last_terminal_broadcast", None)
                    closeup_request_id = (
                        last_terminal(session_id) if callable(last_terminal) else None
                    )
                    await _deliver(
                        _quiet_round_status_payload(
                            session_id,
                            round_id,
                            request_id=closeup_request_id,
                            member_count=parsed.get("member_count"),
                        ),
                    )
                    terminal_broadcasted = True
                    # Do not finalize the team here: the leader stream stays open
                    # after idle and still owns the team. The round itself is
                    # finished though (#9035): release it so the persistent
                    # response owner parks and the versioned projection goes idle
                    # (page shows "done") instead of staying RUNNING until the
                    # stream eventually ends. The next input begins a fresh round,
                    # which resumes the parked owner.
                    from jiuwenswarm.enterprise.edition import is_enterprise

                    if is_enterprise() and idle_release_candidate is not None:
                        if callable(is_stale_idle) and is_stale_idle(
                            session_id,
                            idle_stream_id,
                            idle_epoch,
                        ):
                            logger.info(
                                "[TeamHelpers] idle round release skipped "
                                "(stale activity epoch): channel_id=%s session_id=%s "
                                "stream_id=%s idle_epoch=%s",
                                _resolve_channel_id(channel_id),
                                session_id,
                                idle_stream_id,
                                idle_epoch,
                            )
                            continue
                        _release_idle_round = getattr(tm, "release_idle_round", None)
                        if callable(_release_idle_round):
                            try:
                                await _release_idle_round(
                                    session_id,
                                    expected_request_id=idle_release_candidate,
                                )
                            except Exception:
                                logger.warning(
                                    "[TeamHelpers] idle round release failed: "
                                    "channel_id=%s session_id=%s",
                                    _resolve_channel_id(channel_id),
                                    session_id,
                                    exc_info=True,
                                )
                    continue
                elif (
                    is_leader
                    and parsed.get("event_type") == "chat.tool_result"
                    and _bare_tool_name(str(parsed.get("tool_name") or "")) in _ROSTER_MUTATING_TOOLS
                ):
                    # The leader just added members. They exist in the database
                    # but stay silent until something starts them, so announce
                    # the roster now — that is what makes them addressable, and
                    # addressing one is what starts it.
                    await _deliver(parsed)
                    await _announce_team_roster(
                        channel_id,
                        session_id,
                        roster_team_name,
                        announced_members,
                    )
                    continue
                elif parsed.get("event_type") == "chat.error":
                    error = parsed.get("error")
                    if isinstance(error, str) and is_rejected_model_api_key(error):
                        logger.warning(
                            "[TeamStream] Model API key rejected (HTTP 401, SDK 181001) "
                            "session_id=%s round_id=%s",
                            session_id,
                            round_id,
                        )
                        parsed["detail_key"] = "chat.modelApiKeyRejected"
                        parsed["error"] = "The model provider rejected the API key."
                    await _deliver(parsed)
                    if is_leader:
                        await _deliver(
                            {
                                "event_type": "chat.final",
                                "content": "",
                                "session_id": session_id,
                                "rid": round_id,
                            },
                        )
                        logger.info(
                            "[TeamProcessingStatus] generated: original_event=chat.error channel_id=%s "
                            "session_id=%s request_id=%s team_id=%s round_id=%s "
                            "is_processing=False is_complete=True",
                            _resolve_channel_id(channel_id),
                            session_id,
                            round_request_id,
                            roster_team_name,
                            round_id,
                        )
                        await _deliver(
                            {
                                "event_type": "chat.processing_status",
                                "session_id": session_id,
                                "rid": round_id,
                                "is_processing": False,
                                "is_complete": True,
                            },
                        )
                        terminal_broadcasted = True
                    continue
                if parsed.get("event_type") == "chat.final":
                    if npc_team:
                        speaker = str(getattr(chunk, "source_member", None) or "")
                        if is_leader:
                            speaker = team_spec.leader.member_name
                            parsed["display_name"] = team_spec.leader.display_name
                        elif speaker in npc_titles:
                            parsed["display_name"] = npc_titles[speaker]
                        else:
                            continue
                        parsed["member_name"] = speaker
                    # A persistent Team stream may emit several leader finals
                    # within one real round.  They are result content, not a
                    # lifecycle boundary.  Only team.completed/team.idle,
                    # leader error, or stream close emits the terminal
                    # processing_status; otherwise an early final can release
                    # admission and a later final/terminal pair can corrupt the
                    # next round's waiter and ownership.
                    await _deliver(parsed)
                    continue
                if parsed.get("event_type") == "chat.processing_status":
                    is_terminal_status = parsed.get("is_processing") is False and parsed.get("is_complete") is True
                    logger.log(
                        logging.INFO if is_terminal_status else logging.DEBUG,
                        "[TeamProcessingStatus] runner_frame: original_event=%s session_id=%s "
                        "request_id=%s round_id=%s is_processing=%s is_complete=%s",
                        getattr(chunk, "type", None),
                        session_id,
                        round_request_id,
                        round_id,
                        parsed.get("is_processing"),
                        parsed.get("is_complete"),
                    )
                await _deliver(parsed)

        # If stream ended without any chunks, broadcast an error event
        if received_chunks == 0:
            logger.warning(
                "[TeamHelpers] stream ended with no output: channel_id=%s session_id=%s",
                _resolve_channel_id(channel_id),
                session_id,
            )
            await _deliver(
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
        if silent_pending:
            _finish_silent_startup(RuntimeError("Team runtime recovery was cancelled"))
        logger.info(
            "[TeamHelpers] stream cancelled: channel_id=%s session_id=%s",
            _resolve_channel_id(channel_id),
            session_id,
        )
        raise
    except Exception as exc:
        if silent_pending:
            _finish_silent_startup(RuntimeError(f"Team runtime recovery failed: {exc}"))
        logger.error(
            "[TeamHelpers] stream failed: channel_id=%s session_id=%s error=%s",
            _resolve_channel_id(channel_id),
            session_id,
            exc,
            exc_info=True,
        )
        try:
            await _deliver(
                {
                    "event_type": "chat.error",
                    "error": mask_sensitive(str(exc)),
                    "session_id": session_id,
                },
            )
        except asyncio.CancelledError:
            stream_cancelled = True
            raise
    finally:
        suppress_silent_terminal = silent and not silent_ready
        if silent_pending:
            _finish_silent_startup(
                RuntimeError("Team runtime recovery ended before runtime was ready")
            )
        if recovery_token is not None and not stream_cancelled:
            from jiuwenswarm.server.runtime.team_recovery import snapshot as recovery_snapshot

            try:
                state = await asyncio.to_thread(recovery_snapshot, session_id)
                if state.get("state") in {"running", "restored"}:
                    # A finite stream may close without an SDK terminal marker.
                    # That is not permission to resurrect its old work next boot.
                    await _observe_recovery({"event_type": "team.idle"})
            except Exception:
                logger.warning(
                    "[TeamHelpers] final recovery observation failed session=%s", session_id, exc_info=True,
                )
        # Flush & close the stream trace logger if one was opened.
        if lg is not None:
            try:
                lg.flush()
            except Exception as e:
                logger.warning(f"TeamStreamLogger flush failed, error is {e}")
        try:
            if not stream_cancelled and not terminal_broadcasted and not suppress_silent_terminal:
                # Broadcast team.completed so cron round watchers (both the
                # adapter's bounded round waiter and the cron
                # scheduler's own round_state) can finalise when the stream
                # ends normally without a terminal event.  A cancelled stream
                # must not re-enter bounded waiter backpressure during cleanup.
                await _broadcast_team_state_snapshot(channel_id, session_id)
                # Also broadcast chat.processing_status{is_processing:False} so
                # the frontend gets an explicit terminal signal even when the
                # agent-core team stream generator silently returns without
                # emitting team.completed / team.idle.
                try:
                    await _deliver(
                        {
                            "event_type": "chat.processing_status",
                            "session_id": session_id,
                            "rid": round_id,
                            "is_processing": False,
                            "is_complete": True,
                        },
                    )
                    logger.info(
                        "[TeamHelpers] team finally completed: source=stream_finally is_processing=False "
                        "channel_id=%s session_id=%s round_id=%s",
                        _resolve_channel_id(channel_id),
                        session_id,
                        round_id,
                    )
                except Exception:
                    logger.debug(
                        "[TeamHelpers] failed to broadcast team.completed on stream end: "
                        "session_id=%s",
                        session_id,
                    )
                await _finalize_org_bound_team_after_idle(
                    session_id=session_id,
                    team_name=roster_team_name,
                )
        finally:
            # Registry release must run even if cancellation arrives while a
            # normal stream is delivering its final snapshot.
            team_manager = get_team_manager(channel_id)
            try:
                try:
                    if writer is not None:
                        # Mirror the durable pipeline's stream end: only trailing
                        # reasoning gets a fallback record; half-streamed final
                        # text is deliberately not written as a chat.final.
                        await writer.flush_pending_reasoning()
                except Exception:
                    logger.debug(
                        "[TeamHelpers] unattended history reasoning flush failed: "
                        "session_id=%s",
                        session_id,
                        exc_info=True,
                    )
                release_current_round = getattr(
                    team_manager, "release_current_round", None
                )
                if callable(release_current_round):
                    await release_current_round(session_id)
                if hold_refresh_task is not None:
                    hold_refresh_task.cancel()
                    try:
                        await hold_refresh_task
                    except (asyncio.CancelledError, Exception):
                        pass
                try:
                    await _release_stream_team_create(session_id)
                except Exception:
                    logger.debug(
                        "[TeamHelpers] stream end team-create release failed: session_id=%s",
                        session_id,
                        exc_info=True,
                    )
            finally:
                # The registration drops must not be skipped when
                # release_current_round raised or was cancelled: a stale
                # stream task would classify the next message as a follow-up
                # of the dead runtime. These steps are plain registry
                # operations with no awaits, so they complete even under
                # cancellation, and they run BEFORE the gate release below so
                # no message is admitted against leftover registrations.
                team_manager.clear_pending_runtime(session_id)
                clear_active_runtime = getattr(team_manager, "clear_active_runtime", None)
                if callable(clear_active_runtime):
                    clear_active_runtime(session_id)
                _pop_team_stream_task(
                    team_manager,
                    session_id,
                    generation=generation,
                )
                # Release the completed-stream hold even when a cleanup step
                # raised above — otherwise new input would queue forever on a
                # gate nobody will ever open again. The registration stays
                # paired with this release (never an ownerless release), and
                # it runs last so the ancillary cleanup settles before new
                # input is admitted.
                if completed_teardown_hold:
                    end_hold = getattr(team_manager, "end_request_stop", None)
                    if callable(end_hold):
                        end_hold(session_id)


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
            await run_history_io(_persist_team_history_event, channel_id, session_id, event)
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
    # paused stays in_progress (same column, same start time) but freezes the
    # board's visual progress: the board eases in_progress tasks toward 85% on
    # wall-clock alone, so an untouched paused phase keeps creeping, while a
    # status change to blocked/pending snaps the bar to zero. progress_frozen
    # (set below) stops the easing clock instead; "running" thaws it.
    "paused": ("team.task.paused", "in_progress"),
    "completed": ("team.task.completed", "completed"),
    "failed": ("team.task.cancelled", "cancelled"),
    "stopped": ("team.task.cancelled", "cancelled"),
}

# At workflow terminal status, a phase still "planned" never started (script
# returned without calling agent(), or failed early). workflow_state keeps
# "planned" on purpose (TUI snapshot shows "not executed"), but the web task
# panel maps "planned" to "pending" (waiting), leaving a stale card forever.
# Folded here at the web conversion layer: terminal planned -> team.task.skipped
# / cancelled, clearing the card. type=skipped distinguishes it from a run
# aborted mid-flight (stopped -> team.task.cancelled). content carries an i18n
# key (prefixed "i18n:") so the frontend translates it per the current UI
# language; plain user/agent text is never prefixed.
_WF_TERMINAL_PLANNED_TASK: tuple[str, str] = ("team.task.skipped", "cancelled")
_WF_TERMINAL_PLANNED_CONTENT = "i18n:team.taskDetail.skipReasonPlanned"


def _team_event_envelope(
    category: str, session_id: str, event: dict[str, Any]
) -> dict[str, Any]:
    """Wrap an inner team event dict in the standard broadcast envelope.

    The emission time rides on the inner event: the frontend dedups identical
    payloads within 1.5s, so a phase status that legitimately repeats (a card
    re-entered between same-phase agent events) must carry a distinguishing
    timestamp or the second emission is dropped as a redelivery and the task
    card sticks on the stale status.
    """
    event = {**event, "timestamp": int(time.time() * 1000)}
    return {"event_type": category, "session_id": session_id, "event": event}


def _wf_spawned_member_event(
    run_id: str,
    team_id: str,
    agent: dict[str, Any],
    *,
    status: str,
) -> dict[str, Any]:
    """Build the spawned ``team.member`` event for a workflow worker.

    Single construction point shared by the live conversion
    (``_workflow_updated_to_team_events``) and the team snapshot replay, so a
    mirrored member always carries the same identity fields. The caller
    supplies the member ``status``: the live path always spawns ``busy`` and
    lands the real status in a later status_changed, while the snapshot replay
    maps the agent node status directly (no follow-up delta exists there).
    """
    agent_id = str(agent.get("id") or "")
    event: dict[str, Any] = {
        "type": "team.member.spawned",
        "team_id": team_id,
        "member_id": f"{run_id}:{agent_id}",
        "name": agent.get("name") or agent_id,
        "status": status,
        "workflow_run_id": run_id,
    }
    # Expert nodes keep the same shape as plain workers (name = script label) and
    # carry the expert identity alongside, so the roster can show it as a hint
    # without losing the label — the one thing that tells two calls of one expert apart.
    if agent.get("agent_template"):
        event["agent_template"] = agent["agent_template"]
        event["display_name"] = agent.get("display_name") or agent["agent_template"]
    # Identity fields the frontend uses to resolve the member's avatar, kept
    # aligned with the roster so the member list and the workflow tree show
    # the same face.
    if agent.get("agent_type"):
        event["cli_agent"] = agent["agent_type"]
    elif agent.get("kind") == "human":
        # ``role`` only drives avatar rendering (the frontend maps
        # role == "human_agent" to the human face). ``mode == "human"`` is the
        # human-member flag that opens the "invite a human" share-command card
        # (the frontend gates that card on mode alone), so it is deliberately
        # omitted here: a workflow human node is an inline question to the
        # current session user, not an invitable roster member — keep the
        # avatar, never fire the invite card.
        event["role"] = TeamRole.HUMAN_AGENT.value
    return event


def _wf_agent_status_to_member_status(agent_status: str) -> str:
    """Map a workflow agent node status onto the member busy/idle/error convention.

    The live mirror spawns a worker ``busy`` and only lands the raw terminal
    status through a later status_changed. The snapshot replay emits a single
    spawned event per node with no follow-up delta, so it folds that two-step
    result in: a node still producing (running, awaiting a human reply, or
    paused mid-flight) stays ``busy`` — a paused agent's work is suspended but
    will resume, so the board must keep showing it as active, not idle.

    A failed node maps to ``error`` so the roster shows a red dot instead of
    hiding the failure behind an idle/green indicator. Other terminal states
    (completed, cancelled, stopped) map to ``idle`` — the worker is done and
    available, not in error.
    """
    if agent_status in ("running", "waiting_for_human", "paused"):
        return "busy"
    if agent_status in ("failed", "error"):
        return "error"
    return "idle"


@dataclass(slots=True)
class _WorkflowMirrorDedup:
    """Session-scoped dedup tables behind the ``workflow.updated`` → team mirror.

    The tables belong to the workflow handler (they must outlive one consumer
    loop so a resume replay is not re-emitted); this bundle only carries them
    by reference into the converter.
    """

    seen_phase: dict[str, str] = field(default_factory=dict)
    seen_agent: dict[str, str] = field(default_factory=dict)
    spawned_members: set[str] = field(default_factory=set)
    seen_activity: dict[str, set[tuple[str, str]]] = field(default_factory=dict)


def _workflow_updated_to_team_events(
    event: dict[str, Any],
    session_id: str,
    dedup: _WorkflowMirrorDedup,
) -> list[dict[str, Any]]:
    """Convert one ``workflow.updated`` event into web ``team.member`` / ``team.task`` events.

    Each swarmflow phase becomes a ``team.task`` and each worker (agent) becomes a
    ``team.member``. Only status *changes* produce events — the ``workflow.updated``
    delta repeatedly re-includes a running phase (once per agent that starts inside
    it), so ``dedup.seen_phase`` / ``dedup.seen_agent`` dedup by last-observed status.

    Worker tool activity mirrors onto the member call list through the same
    ``chat.tool_call`` / ``chat.tool_result`` frames real teammates produce
    (``role="teammate"`` + ``member_name`` gate the frontend into its existing
    hidden-teammate execution-event chain): a ``tool_call`` row emits one
    ``chat.tool_call`` frame, a paired ``tool_result_preview`` emits a matching
    ``chat.tool_result`` frame with the same ``tool_call_id`` (the frontend's
    existing call/result pairing links them), and an orphan ``tool_result`` row
    emits a lone ``chat.tool_result`` frame. ``dedup.seen_activity`` (per member,
    ``(type, tool_call_id)`` keys) dedups rows that a later delta re-includes.
    """
    if event.get("event_type") != "workflow.updated":
        return []

    wf = event.get("workflow") or {}
    run_id = str(wf.get("id") or "")
    team_id = str(wf.get("name") or run_id or "swarmflow")
    if not run_id:
        return []
    seen_phase = dedup.seen_phase
    seen_agent = dedup.seen_agent
    spawned_members = dedup.spawned_members
    seen_activity = dedup.seen_activity

    # At workflow terminal status, a still-planned phase never started; map it
    # via _WF_TERMINAL_PLANNED_TASK to skipped/cancelled with a reason string,
    # so the task panel does not leave a stale waiting card.
    wf_status = (wf.get("status") or "").strip()
    wf_terminal = wf_status in ("completed", "failed", "stopped")

    out: list[dict[str, Any]] = []

    for phase in wf.get("phases", []) or []:
        phase_id = phase.get("id")
        status = phase.get("status")
        if not phase_id or not status:
            continue
        task_id = f"{run_id}:{phase_id}"
        terminal_planned = wf_terminal and status == "planned"
        # Use a suffixed seen_phase key for terminal planned so the skipped
        # record does not clobber / get clobbered by the non-terminal pending
        # record, which would drop the second event via dedup.
        seen_key = f"{task_id}#skipped" if terminal_planned else task_id
        effective_status = "skipped" if terminal_planned else status
        if seen_phase.get(seen_key) != effective_status:
            seen_phase[seen_key] = effective_status
            mapping = (
                _WF_TERMINAL_PLANNED_TASK
                if terminal_planned
                else _WF_PHASE_STATUS_TO_TASK.get(status)
            )
            if mapping is not None:
                task_type, task_status = mapping
                task_event: dict[str, Any] = {
                    "type": task_type,
                    "team_id": team_id,
                    "task_id": task_id,
                    "title": phase.get("name") or phase_id,
                    "status": task_status,
                    "workflow_run_id": run_id,
                }
                if status in ("paused", "running"):
                    task_event["progress_frozen"] = status == "paused"
                if terminal_planned:
                    task_event["content"] = _WF_TERMINAL_PLANNED_CONTENT
                out.append(
                    _team_event_envelope("team.task", session_id, task_event)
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
                        _wf_spawned_member_event(run_id, team_id, agent, status="busy"),
                    )
                )

            if seen_agent.get(member_id) != agent_status:
                old_status = seen_agent.get(member_id, "busy")
                seen_agent[member_id] = agent_status
                # Map the raw workflow agent status onto the member busy/idle
                # convention before emitting: a paused agent is still busy (its
                # work is suspended, not finished), and the frontend renders
                # member status from this field. Compare mapped values so a
                # paused→running resume still emits a status_changed when the
                # mapped status differs from the previous mapped status.
                mapped_new = _wf_agent_status_to_member_status(agent_status)
                mapped_old = _wf_agent_status_to_member_status(old_status)
                if mapped_new != mapped_old:
                    out.append(
                        _team_event_envelope(
                            "team.member",
                            session_id,
                            {
                                "type": "team.member.status_changed",
                                "team_id": team_id,
                                "member_id": member_id,
                                "old_status": mapped_old,
                                "new_status": mapped_new,
                                "workflow_run_id": run_id,
                            },
                        )
                    )

            # Mirror worker tool activity into the member call list. Each row
            # becomes the same chat.tool_call / chat.tool_result frame real
            # teammates produce, keyed on the worker mirror; a paired
            # tool_result_preview emits a matching chat.tool_result frame with
            # the same tool_call_id so the frontend pairs call + result.
            activity = agent.get("activity") or []
            if activity:
                seen_rows = seen_activity.setdefault(member_id, set())
                for row in activity:
                    if not isinstance(row, dict):
                        continue
                    row_type = row.get("type")
                    tool_call_id = row.get("tool_call_id")
                    row_content = row.get("content") or ""
                    row_key = (
                        row_type,
                        tool_call_id if tool_call_id else f"no-id:{row_content}",
                    )
                    # role=teammate + member_name gate the frame into the
                    # frontend's hidden-teammate execution-event chain, exactly
                    # like _enrich_teammate_event does for real teammate frames.
                    base: dict[str, Any] = {
                        "session_id": session_id,
                        "role": TeamRole.TEAMMATE.value,
                        "member_name": member_id,
                    }
                    if row.get("timestamp"):
                        base["timestamp"] = row["timestamp"]
                    preview = row.get("tool_result_preview") if row_type == "tool_call" else None
                    preview_key = (
                        "tool_result",
                        tool_call_id if tool_call_id else f"no-id:{preview or ''}",
                    )
                    if row_key in seen_rows:
                        # The call row was mirrored before its result paired back
                        # (the call outlived the activity batch window): the
                        # preview is the only new information, so emit just its
                        # result frame — once.
                        if preview is not None and preview_key not in seen_rows:
                            seen_rows.add(preview_key)
                            out.append(_activity_result_frame(base, row, tool_call_id, preview))
                        continue
                    seen_rows.add(row_key)
                    if row_type == "tool_call":
                        frame: dict[str, Any] = {
                            **base,
                            "event_type": "chat.tool_call",
                            # name rides the nested tool_call (the normalizer's
                            # first candidate); description carries the row
                            # content so the member call list renders it
                            # (description is its first display candidate).
                            "tool_call": {
                                "name": row.get("tool_name") or "unknown",
                                "description": row_content,
                            },
                        }
                        if tool_call_id:
                            frame["tool_call"]["id"] = tool_call_id
                        out.append(frame)
                        if preview is not None:
                            seen_rows.add(preview_key)
                            out.append(_activity_result_frame(base, row, tool_call_id, preview))
                    elif row_type == "tool_result":
                        out.append(_activity_result_frame(base, row, tool_call_id, row_content))

    return out


def _activity_result_frame(
    base: dict[str, Any], row: dict[str, Any], tool_call_id: Any, result: str,
) -> dict[str, Any]:
    """One ``chat.tool_result`` frame for a mirrored activity row (paired or orphan)."""
    return {
        **base,
        "event_type": "chat.tool_result",
        "tool_name": row.get("tool_name") or "unknown",
        **({"tool_call_id": tool_call_id} if tool_call_id else {}),
        "result": result or "",
    }


def _detect_human_waiting_prompts(
    wf: dict[str, Any],
    session_id: str,
    seen_human_waiting: set[str],
) -> list[dict[str, Any]]:
    """检测新进入 waiting_for_human 的 human/human_session agent。

    为每个**首次**进入 waiting_for_human 的 agent 生成一个
    ``chat.ask_user_question`` 事件，使 web 端 ``InteractionPrompt``
    能展示 human_prompt 并收集用户回复。agent 离开该状态后从集合
    移除，允许后续多轮 human_session 再次触发。
    """
    out: list[dict[str, Any]] = []
    run_id = str(wf.get("id") or "")
    if not run_id:
        return out

    for phase in wf.get("phases", []) or []:
        phase_name = phase.get("name") or phase.get("id") or ""
        for agent in phase.get("agents", []) or []:
            agent_id = agent.get("id") or ""
            agent_status = agent.get("status") or ""
            member_key = f"{run_id}:{agent_id}"

            if agent_status == "waiting_for_human" and member_key not in seen_human_waiting:
                seen_human_waiting.add(member_key)
                correlation_id = agent.get("correlation_id") or agent_id
                agent_name = agent.get("name") or agent_id
                human_prompt = agent.get("human_prompt") or ""

                out.append({
                    "event_type": "chat.ask_user_question",
                    "session_id": session_id,
                    "request_id": f"swarmflow:{run_id}:{correlation_id}",
                    "source": "swarmflow_human",
                    "questions": [{
                        "question": human_prompt or "(SwarmFlow is waiting for your input)",
                        "header": f"{agent_name} · {phase_name}",
                        "options": [],
                        "multi_select": False,
                    }],
                    "swarmflow_meta": {
                        "run_id": run_id,
                        "correlation_id": correlation_id,
                        "agent_id": agent_id,
                        "agent_name": agent_name,
                        # Run attribution for the popup: executor member name
                        # (None = no team context) + the run's META name.
                        "executor": wf.get("executor"),
                        "workflow_name": wf.get("name"),
                    },
                })
            elif agent_status != "waiting_for_human" and member_key in seen_human_waiting:
                seen_human_waiting.discard(member_key)

    return out


async def _consume_workflow_events(
    channel_id: str | None,
    session_id: str,
    workflow_handler: WorkflowMonitorHandler,
) -> None:
    """Consume workflow events in the background and broadcast them.

    所有通道都收到原始 ``workflow.updated`` 事件（供 web 端树视图渲染）。
    非 TUI 通道额外转换为 ``team.member`` / ``team.task`` 扁平事件（向后兼容），
    并检测 ``waiting_for_human`` agent 生成 ``chat.ask_user_question`` 事件。
    """
    is_tui = _resolve_channel_id(channel_id) == "tui"
    # Phase/agent dedup lives on the handler (session-scoped): this loop is
    # cancelled on team pause, and a resume relaunch replays the cached
    # prefix — a fresh per-loop table would re-emit the replay as new tasks.
    mirror_dedup = _WorkflowMirrorDedup(
        seen_phase=workflow_handler.seen_phase,
        seen_agent=workflow_handler.seen_agent,
        spawned_members=workflow_handler.spawned_members,
        seen_activity=workflow_handler.seen_activity,
    )
    # Handler-scoped like the four above: a pause cancels this loop and the
    # resume relaunch re-broadcasts the waiting state — a per-loop table would
    # re-pop the same ask_user_question.
    seen_human_waiting = workflow_handler.seen_human_waiting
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
            wf_status = (wf.get("status") or "").strip()

            # ── 所有通道都广播原始 workflow.updated（供 web 树视图渲染）──
            # channel_id 随事件传下去：终态事件在 waiter 已被 cancel 拆除时，
            # broadcast_event 用它走 gateway server-push 兜底投递。
            await _broadcast_event(channel_id, session_id, event)

            # The idle guard may be holding a swallowed team.idle for this
            # session. A pause / stop takes the run out of the active set
            # without waking the leader, so nothing else will re-emit idle:
            # release it here, same shape the guard would have broadcast.
            # Natural completion / failure must NOT release it — the completion
            # injection wakes the leader, whose own idle turns the lamp off
            # after it reports; releasing on the last agent_completed turned
            # the lamp off ~12ms before that wake-up and it flickered back on.
            run_states = getattr(workflow_handler, "get_run_states", lambda: {})()
            if wf_status in ("paused", "stopped") and not any(
                _run_lamp_active(r) for r in run_states.values()
            ):
                held = get_team_manager(channel_id).pop_held_idle(session_id)
                if held is not None:
                    logger.info(
                        "[TeamHelpers] releasing held team.idle (no active run): "
                        "original_event=workflow.updated is_processing=False workflow_status=%s "
                        "channel_id=%s session_id=%s round_id=%s",
                        wf_status,
                        _resolve_channel_id(channel_id), session_id,
                        held.get("rid"),
                    )
                    await _broadcast_event(
                        channel_id,
                        session_id,
                        {
                            "event_type": "chat.processing_status",
                            "session_id": session_id,
                            "rid": held.get("rid"),
                            "is_processing": False,
                            "is_complete": True,
                            "member_count": held.get("member_count"),
                        },
                    )

            if is_tui:
                # TUI: 只需原始事件 + 终态检查
                if wf_status in ("completed", "failed", "stopped"):
                    logger.info(
                        "[TeamHelpers] workflow terminal: channel_id=%s session_id=%s wf_status=%s",
                        _resolve_channel_id(channel_id), session_id, wf_status,
                    )
                continue

            # ── 非 TUI: 额外转换扁平 team.task/team.member 事件（向后兼容）──
            for team_ev in _workflow_updated_to_team_events(
                event, session_id, mirror_dedup,
            ):
                await run_history_io(_persist_team_history_event, channel_id, session_id, team_ev)
                await _broadcast_event(channel_id, session_id, team_ev)

            # ── 非 TUI: 检测 waiting_for_human → chat.ask_user_question ──
            # Attribution rides only the top-level (started/paused) deltas by
            # convention; the human-waiting agent change arrives as a phase
            # delta without it, so enrich from the run state for the popup.
            run_state = run_states.get(str(wf.get("id") or ""))
            human_wf = (
                {**wf, "executor": run_state.executor}
                if run_state is not None else wf
            )
            for human_ev in _detect_human_waiting_prompts(human_wf, session_id, seen_human_waiting):
                await _broadcast_event(channel_id, session_id, human_ev)

            # ── 终态处理 ──
            if wf_status in ("completed", "failed", "stopped"):
                logger.info(
                    "[TeamHelpers] workflow terminal: channel_id=%s session_id=%s wf_status=%s",
                    _resolve_channel_id(channel_id), session_id, wf_status,
                )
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


@dataclass
class _RoundHistoryContext:
    """Identity of the Team round that currently owns unattended history writes."""

    request_id: str
    cross_session_marker: dict[str, Any] | None


# Keyed by session_id only: Team runtime resources are identified by
# (session_id, generation) and channel_id never participates in instance
# selection, so a follow-up from any channel must hit the entry.
_ACTIVE_ROUND_HISTORY_CONTEXT: dict[str, _RoundHistoryContext] = {}

# Event types that end the current output segment: the durable pipeline
# flushes accumulated delta text before persisting them.
_UNATTENDED_BOUNDARY_EVENT_TYPES = (
    "chat.tool_call",
    "chat.ask_user_question",
    "harness.activate_interaction",
)


class _UnattendedTeamRoundHistoryWriter:
    """Persist Team chat events that no response waiter received.

    The session-level producer must keep consuming and persisting Runner
    events even when no foreground waiter is attached.  Team chat history is
    normally written by the waiter-attached response stream
    (``process_message_stream``'s durable pipeline); this writer mirrors
    those rules for the frames that land on nobody, so a mailbox-driven
    round stays visible when the user later opens the Session.

    Known divergences from the durable pipeline (accepted, follow-ups):
    teammate A2UI block buffering and ``context.compression_state`` are not
    mirrored, so those frames keep their raw payload.
    """

    def __init__(
        self,
        *,
        channel_id: str | None,
        session_id: str,
        request_id: str,
        cross_session_marker: dict[str, Any] | None,
        mode: str = "team",
        event_metadata: dict[str, Any] | None = None,
    ) -> None:
        self._channel_id = channel_id
        self._session_id = session_id
        self._request_id = str(request_id or "").strip()
        self._cross_session_marker = cross_session_marker
        self._mode = mode
        self._event_metadata = dict(event_metadata or {})
        self._record_sequence = 0
        self._pending_final_chunks: list[str] = []
        self._pending_final_started_at: float | None = None
        self._pending_final_order: Any = None
        self._pending_reasoning_chunks: list[str] = []
        self._reasoning_started_at_ms: float | None = None
        self._reasoning_updated_at_ms: float | None = None
        self._reasoning_order: Any = None
        self._durable_final_content = ""
        self._pending_team_segment_id: str | None = None

    @property
    def request_id(self) -> str:
        """Return the request identity used for the records this writer emits."""
        return self._request_id

    @property
    def cross_session_marker(self) -> dict[str, Any] | None:
        """Return the cross-Session marker attached to the records."""
        return self._cross_session_marker

    async def observe(self, event: dict[str, Any]) -> None:
        """Apply the durable pipeline rules to one unattended event."""
        if not isinstance(event, dict):
            return
        evt_type = str(event.get("event_type") or "")
        recordable = (
            evt_type.startswith("chat.")
            or evt_type == "context.usage"
            or evt_type == "team.message"
        )
        if not recordable:
            return
        if evt_type.startswith("chat.processing_status"):
            # Control frames carry no restorable payload; the history shell
            # filter would drop them anyway, so skip the write entirely.
            return
        if evt_type == "chat.llm_call_start" and event.get("team_output_segment_id"):
            await self.flush_pending_final()
        if evt_type == "chat.delta":
            content = str(event.get("content") or "")
            if content:
                if self._pending_final_started_at is None:
                    self._pending_final_started_at = time.time()
                    self._pending_final_order = event.get("output_order")
                    self._pending_team_segment_id = event.get("team_output_segment_id")
                self._pending_final_chunks.append(content)
            return
        if evt_type == "chat.reasoning":
            content = str(event.get("content") or "")
            if content:
                if self._reasoning_started_at_ms is None:
                    self._reasoning_started_at_ms = time.time() * 1000
                    self._reasoning_order = event.get("output_order")
                self._reasoning_updated_at_ms = time.time() * 1000
                self._pending_reasoning_chunks.append(content)
            return
        if evt_type in _UNATTENDED_BOUNDARY_EVENT_TYPES:
            await self.flush_pending_final()
            await self._record_event(event, evt_type)
            return
        if evt_type == "chat.final":
            # The event dict is shared with the broadcast path (and possibly
            # other observers), so final_mode is added to the record's extra
            # instead of mutating the payload in place.
            content = str(event.get("content") or "")
            if content:
                # A non-empty final carries the whole segment text; the
                # accumulated deltas are the same text and are discarded,
                # mirroring the durable pipeline's non-empty final branch.
                segment_started_at = self._pending_final_started_at
                self._reset_pending_final()
                await self._record_event(
                    event, evt_type, segment_started_at=segment_started_at
                )
            else:
                # An empty final is only a segment boundary: the bubble text
                # is whatever the deltas accumulated, so flush it as one
                # record (the empty final itself is filtered as a shell).
                await self.flush_pending_final()
            return
        await self._record_event(event, evt_type)

    async def handover(self, event: dict[str, Any]) -> None:
        """React to a delivered event after a waiter took over the stream.

        The waiter's own durable pipeline persists what it receives, so the
        handover must never duplicate a segment it will write itself: a
        non-empty final carries the whole segment (discard our deltas), while
        boundary events flush the pre-attach text that the consumer cannot
        see (its accumulation starts after the attach).
        """
        evt_type = str(event.get("event_type") or "")
        content = str(event.get("content") or "").strip()
        if (
            evt_type == "chat.delta"
            and self._pending_team_segment_id
            and self._pending_team_segment_id == event.get("team_output_segment_id")
        ):
            # If a boundary arrives without a full final, the waiter will save
            # the suffix under the live ID. Give our unseen prefix its own ID.
            self._pending_team_segment_id = uuid4().hex
        if evt_type == "chat.final" and content:
            self._reset_pending_final()
            # The consumer attaches only its own (post-attach) reasoning to
            # the final; keep the pre-attach reasoning as a standalone record.
            await self.flush_pending_reasoning()
            return
        is_leader_segment_start = (
            evt_type == "chat.llm_call_start" and bool(event.get("team_output_segment_id"))
        )
        if (
            evt_type in _UNATTENDED_BOUNDARY_EVENT_TYPES
            or evt_type == "chat.final"
            or is_leader_segment_start
        ):
            await self.flush_pending_final()
            return
        # Other events leave the buffers untouched: the next boundary, a
        # non-empty final, or the stream end resolves them.

    async def flush_pending_final(self) -> None:
        """Flush accumulated delta text as one chat.final record."""
        pending_text = "".join(self._pending_final_chunks)
        segment_started_at = self._pending_final_started_at
        segment_order = self._pending_final_order
        segment_id = self._pending_team_segment_id
        self._reset_pending_final()
        if not pending_text or (not segment_id and pending_text == self._durable_final_content):
            return
        extra_fields: dict[str, Any] = {}
        if segment_order is not None:
            extra_fields["output_order"] = segment_order
        if segment_id:
            extra_fields["team_output_segment_id"] = segment_id
        extra_fields = self._attach_reasoning_content(extra_fields)
        extra_fields = with_cross_session_history_metadata(
            extra_fields, self._cross_session_marker
        ) or {}
        record_timestamp = resolve_final_record_timestamp(
            event_type="chat.final",
            segment_started_at=segment_started_at,
            extra_fields=extra_fields,
        )
        await run_history_io(
            append_history_record,
            session_id=self._session_id,
            request_id=self._request_id,
            channel_id=_resolve_channel_id(self._channel_id),
            role="assistant",
            event_type="chat.final",
            content=pending_text,
            timestamp=record_timestamp,
            extra=self._with_event_metadata(extra_fields),
            mode=self._mode,
        )
        self._durable_final_content = pending_text

    async def flush_pending_reasoning(self) -> None:
        """Persist trailing reasoning as one standalone chat.reasoning record."""
        if not self._pending_reasoning_chunks:
            return
        reasoning_content = "".join(self._pending_reasoning_chunks)
        started_at_ms = self._reasoning_started_at_ms
        order = self._reasoning_order
        updated_at_ms = self._reasoning_updated_at_ms
        self._reset_pending_reasoning()
        if not reasoning_content.strip():
            return
        extra_fields: dict[str, Any] = {"reasoning_content": reasoning_content}
        if order is not None:
            extra_fields["reasoning_output_order"] = order
        if updated_at_ms is not None:
            extra_fields["reasoning_updated_at"] = updated_at_ms
        extra_fields = with_cross_session_history_metadata(
            extra_fields, self._cross_session_marker
        ) or {}
        timestamp = (started_at_ms or time.time() * 1000) / 1000
        await run_history_io(
            append_history_record,
            session_id=self._session_id,
            request_id=self._request_id,
            channel_id=_resolve_channel_id(self._channel_id),
            role="assistant",
            event_type="chat.reasoning",
            content="",
            timestamp=timestamp,
            extra=self._with_event_metadata(extra_fields),
            mode=self._mode,
        )

    async def _record_event(
        self,
        event: dict[str, Any],
        evt_type: str,
        *,
        segment_started_at: float | None = None,
    ) -> None:
        """Persist one event as an assistant history record."""
        extra_fields = {
            key: value
            for key, value in event.items()
            if key not in ("event_type", "content")
        }
        if evt_type == "team.message":
            inner_event = event.get("event")
            if isinstance(inner_event, dict):
                for key, value in inner_event.items():
                    if key not in ("type", "timestamp", "content"):
                        extra_fields[key] = value
        if evt_type == "chat.final":
            extra_fields.setdefault("final_mode", FINAL_MODE_PATCH_SEGMENT)
        if evt_type in ("chat.final", "chat.tool_call"):
            extra_fields = self._attach_reasoning_content(extra_fields) or {}
        extra_fields = with_cross_session_history_metadata(
            extra_fields, self._cross_session_marker
        ) or {}
        record_timestamp = resolve_final_record_timestamp(
            event_type=evt_type,
            segment_started_at=(
                segment_started_at if evt_type == "chat.final" else None
            ),
            extra_fields=extra_fields,
        )
        await run_history_io(
            append_history_record,
            session_id=self._session_id,
            request_id=self._request_id,
            channel_id=_resolve_channel_id(self._channel_id),
            role="assistant",
            event_type=evt_type,
            content=event.get("content") or event.get("error") or "",
            timestamp=record_timestamp,
            extra=self._with_event_metadata(extra_fields),
            mode=self._mode,
        )
        if evt_type == "chat.final":
            self._durable_final_content = str(event.get("content") or "")

    def _with_event_metadata(self, extra_fields: dict[str, Any]) -> dict[str, Any] | None:
        """Keep buffered organization records attributable and uniquely identified."""
        if not self._event_metadata:
            return extra_fields if extra_fields else None
        result = dict(self._event_metadata)
        result.update(extra_fields)
        self._record_sequence += 1
        result["id"] = f"{self._request_id}:{self._record_sequence}:assistant"
        return result

    def _attach_reasoning_content(
        self, extra_fields: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Merge accumulated reasoning into a record's extra fields."""
        if not self._pending_reasoning_chunks:
            return extra_fields
        reasoning_content = "".join(self._pending_reasoning_chunks)
        order = self._reasoning_order
        updated_at_ms = self._reasoning_updated_at_ms
        self._reset_pending_reasoning()
        if not reasoning_content.strip():
            return extra_fields
        result = dict(extra_fields or {})
        result["reasoning_content"] = reasoning_content
        if order is not None:
            result["reasoning_output_order"] = order
        if updated_at_ms is not None:
            result["reasoning_updated_at"] = updated_at_ms
        return result

    def _reset_pending_final(self) -> None:
        self._pending_team_segment_id = None
        self._pending_final_chunks.clear()
        self._pending_final_started_at = None
        self._pending_final_order = None

    def _reset_pending_reasoning(self) -> None:
        self._pending_reasoning_chunks.clear()
        self._reasoning_started_at_ms = None
        self._reasoning_updated_at_ms = None
        self._reasoning_order = None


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
            "team.member.registered",
            "team.member.status_changed",
            "team.member.execution_changed",
            "team.member.shutdown",
        }:
            return
        member_id = str(payload.get("member_id") or "").strip()
        if not member_id:
            return
        if (
            member_event_type in {
                "team.member.status_changed",
                "team.member.execution_changed",
            }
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
    """Push status and approval events for signal-triggered evolution awaiting approval."""
    if not _team_evolution_host_events_enabled(rail):
        return

    from jiuwenswarm.runtime.host_services import RuntimeHostPushTransport

    push_context = EvolutionPushContext(
        transport=RuntimeHostPushTransport(),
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
            if not _team_evolution_host_events_enabled(rail):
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
