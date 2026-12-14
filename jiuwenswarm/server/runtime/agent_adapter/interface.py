# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuWenSwarm Facade - 统一入口与 SDK 适配层.

此模块提供：
- 统一的 JiuWenSwarm 公开 API
- SDK 工厂路由（通过环境变量选择）
- 公共编排逻辑（session 队列、Skills 路由、heartbeat、流式包装）
"""

from __future__ import annotations

import asyncio
import uuid
import inspect
import json
import logging
import re
import shutil
import tempfile
import time
import threading as _threading
from importlib import import_module as _import_module
from concurrent.futures import Future
from contextlib import aclosing
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Tuple

from agent_gateway.common.mode_matrix import (
    canonicalize_mode_text,
    is_code_profile_mode,
    is_team_mode as is_team_runtime_mode,
    is_team_plan_mode,
    is_web_composable_mode,
    read_request_work_mode,
)
from agent_gateway.common.session_message import (
    SESSION_MESSAGE_INTERNAL_KEY,
    with_cross_session_history_metadata,
)
from agent_gateway.common.interrupt_resume import CLIENT_TOOL_INTERRUPT_SOURCE
from agent_gateway.extensions.registry import ExtensionRegistry
from e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
)
from e2a.hooks import AgentServerHookEvents, MemoryHookContext

from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    PLAN_EXECUTE_OPTION_VALUES,
    PLAN_REMINDER_ORIGINAL_QUERY_KEY,
    PLAN_REVISE_OPTION_VALUES,
    PLAN_SKIP_OPTION_VALUES,
    plan_skip_feedback,
)
from jiuwenswarm.agents.harness.common.auto_memory import (
    _execute_auto_memory_extraction,
)
from jiuwenswarm.agents.harness.common.memory.config import (
    get_memory_mode,
    is_auto_memory_enabled,
    is_memory_enabled,
)
from jiuwenswarm.agents.harness.common.memory.plugin import memory_plugin_owns_session
from jiuwenswarm.agents.harness.common.rails.interrupt.resume_protocol import (
    EVOLUTION_INTERRUPT_METADATA_SOURCES,
    is_interrupt_resume_payload,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.permission_options import (
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    REJECT,
    SESSION_ALLOW,
    is_keep_planning_value,
    normalize_option_value,
    resolve_permission_action,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    HOST_USER_ORIGIN_EXTERNAL,
    HOST_USER_ORIGIN_INTERNAL,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    SKILLS_REBUILD_SILENT,
)
from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import (
    USER_INTERACTION_EVENTS,
)
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.common.chat_final import ensure_final_mode_inplace
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.runtime_workspace import RuntimeWorkspacePaths
from jiuwenswarm.common.context_keys import (
    JIUWENSWARM_CHANNEL_CONTEXT_KEY,
    JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY,
)
from jiuwenswarm.common.input_guard import InputTooLongError
from jiuwenswarm.common.eval_mode import NORMAL_MODE, is_eval_mode, is_normal_mode
from jiuwenswarm.common.schema.agent import (
    AgentRequest,
    AgentResponse,
    AgentResponseChunk,
)
from jiuwenswarm.common.schema.message import EventType, ReqMethod
from jiuwenswarm.common.utils import (
    apply_free_search_runtime_defaults,
    configure_skill_library,
    get_agent_home_dir,
    get_agent_workspace_dir,
    get_env_file,
    mask_sensitive,
    migrate_team_skill_views,
)
from jiuwenswarm.dotenv_early import load_dotenv_runtime
from jiuwenswarm.runtime.client_tools import client_tool_answers
from jiuwenswarm.runtime.session.model import (
    TEAM_ATTACH_ONLY_PARAM,
    TEAM_EXECUTION_CONTEXT_METADATA_KEY,
)
from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport
from jiuwenswarm.server.runtime import extension_package_manager as package_manager
from jiuwenswarm.server.runtime.a2ui.runtime.finalizer import (
    should_finalize_a2ui_content,
)
from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import (
    AgentAdapter,
    create_adapter,
    resolve_sdk_choice,
)
from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import (
    STATUSLINE_SETUP_SYSTEM_PROMPT,
    build_statusline_setup_dispatch,
)
from jiuwenswarm.server.runtime.agent_adapter.team_member_stream_history import (
    MEMBER_SEGMENT_BOUNDARY_EVENTS,
    TeamMemberStreamHistory,
    team_member_stream_key,
)
from jiuwenswarm.server.runtime.agent_adapter.prompt_context import prepare_prompt_context
from jiuwenswarm.server.runtime.agent_adapter.user_turn import (
    TEAM_USER_TURN_KEY,
    UserTurn,
)
from jiuwenswarm.server.runtime.session.history_io import (
    run_history_io as _run_history_io,
    skips_process_history,
)
from jiuwenswarm.server.runtime.session.history_context import history_context_request, history_context_stream
from jiuwenswarm.server.runtime.session.session_history import (
    SESSION_REQUEST_COMPLETED_EVENT,
    append_compact_history_records,
    append_history_record,
    collapse_file_content_blocks,
    enqueue_history_request_completion,
    resolve_final_record_timestamp,
)
from jiuwenswarm.server.runtime.session.session_manager import SessionManager
from jiuwenswarm.server.runtime.session_assets import get_session_asset_manager
from jiuwenswarm.server.runtime.skill.archive_store import ARCHIVE_DIRNAME
from jiuwenswarm.server.utils.utils import is_team_params


_LAZY_SKILL_EXPORTS = ("SkillManager", "SkillRpcError")


def _skill_symbol(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module = _import_module("jiuwenswarm.server.runtime.skill.skill_manager")
    for symbol in _LAZY_SKILL_EXPORTS:
        if symbol not in globals():
            globals()[symbol] = getattr(module, symbol)
    return globals()[name]


def __getattr__(name: str) -> Any:
    if name in _LAZY_SKILL_EXPORTS:
        return _skill_symbol(name)
    if name == "TeamA2UIBlockBuffer":
        return _a2ui_symbol(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_SKILL_EXPORTS))


def _a2ui_symbol(name: str) -> Any:
    if name in globals():
        return globals()[name]
    value = getattr(_import_module("jiuwenswarm.server.runtime.a2ui.integration"), name)
    globals()[name] = value
    return value


async def finalize_assistant_response_if_a2ui(*args, **kwargs):
    if "channel" in kwargs and str(kwargs["channel"] or "").strip().lower() != "web":
        return args[0] if args else kwargs["content"]
    from jiuwenswarm.server.runtime.a2ui.integration import finalize_assistant_response_if_a2ui as finalize

    return await finalize(*args, **kwargs)


def _with_request_runtime_context(
    run: object,
    *,
    channel: str,
    skip_a2ui: bool,
) -> dict[str, Any]:
    """Return a copy of ``run`` carrying JiuwenSwarm request metadata."""
    run_data = dict(run) if isinstance(run, dict) else {}
    raw_context = run_data.get("context")
    context = dict(raw_context) if isinstance(raw_context, dict) else {}
    raw_extra = context.get("extra")
    extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}
    extra[JIUWENSWARM_CHANNEL_CONTEXT_KEY] = channel
    if skip_a2ui:
        extra[JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY] = True
    context["extra"] = extra
    run_data["context"] = context
    return run_data


class _TeamPlanApprovalPayloadError(ValueError):
    """Raised when a structured team.plan approval payload is malformed."""


def compute_chat_send_mcp_needed(params: dict[str, Any] | None) -> list[str]:
    """``params.mcp`` ∪ connectors from ``agent_template_name`` / ``plugin_names``.

    Always returns a list (never ``None``). ``reconcile_session_mcp`` still
    filters/strips names. Absent/``[]`` ``mcp`` no longer drops connectors
    declared by this turn's equipment params.
    """
    p = params if isinstance(params, dict) else {}
    mcp = p.get("mcp")
    agent_template_id = p.get("agent_template_name")
    if isinstance(agent_template_id, str) and agent_template_id.strip():
        try:
            agent_template_id = package_manager.resolve_equipment_runtime_id(
                "agent_templates", agent_template_id
            )
        except (TypeError, ValueError):
            pass
    plugin_ids = p.get("plugin_names")
    if isinstance(plugin_ids, list):
        resolved_plugin_ids: list[Any] = []
        for item in plugin_ids:
            if isinstance(item, str) and item.strip():
                try:
                    item = package_manager.resolve_equipment_runtime_id(
                        "plugin_packages", item
                    )
                except (TypeError, ValueError):
                    pass
            resolved_plugin_ids.append(item)
        plugin_ids = resolved_plugin_ids
    connectors = package_manager.collect_connectors_for_packages(
        agent_template_id=agent_template_id,
        plugin_ids=plugin_ids if isinstance(plugin_ids, list) else None,
        skip_missing=True,
    )
    out: list[str] = []
    seen: set[str] = set()
    for item in (mcp if isinstance(mcp, list) else []) + connectors:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def restore_chat_send_equipment_params(
    session_id: str | None,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Fill omitted equipment fields from the session's persisted snapshot.

    Explicit empty values are never overwritten: omission means "keep", while
    ``""`` / ``[]`` mean "clear".
    """
    if not session_id:
        return params
    mode = str(params.get("mode") or "").strip().lower()
    if mode == "auto_harness" or is_team_runtime_mode(mode):
        return params
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_equipment,
    )

    saved = get_session_equipment(session_id)
    for key in ("agent_template_name", "plugin_names", "mcp"):
        if key not in params and key in saved:
            value = saved[key]
            params[key] = list(value) if isinstance(value, list) else value
    return params


def _validate_permission_card_alias(request_id: str, answers: list[dict]) -> bool:
    """Return whether an answer carries a valid deprecated Smart card alias."""

    from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
        RootPermissionQueueError,
    )

    for answer in answers:
        if not isinstance(answer, dict) or "card_id" not in answer:
            continue
        if len(answers) != 1:
            raise RootPermissionQueueError("permission_queue_one_answer_required")
        raw_card_id = answer["card_id"]
        if not isinstance(raw_card_id, str):
            raise RootPermissionQueueError("permission_card_alias_invalid")
        card_id = raw_card_id.strip()
        if not card_id or len(card_id) > 512:
            raise RootPermissionQueueError("permission_card_alias_invalid")
        if card_id != request_id:
            raise RootPermissionQueueError("permission_card_alias_conflict")
        return True
    return False


def _session_message_owns_completion(request: AgentRequest) -> bool:
    """Session-message turns get their terminal row from AgentWebSocketServer."""

    params = request.params if isinstance(request.params, dict) else {}
    return isinstance(params.get(SESSION_MESSAGE_INTERNAL_KEY), dict) or bool(
        getattr(request, "trusted_session_message_route", None)
    )


_COMPLETION_ANNOUNCEMENTS: set[asyncio.Task[None]] = set()

# A writer that died (or a saturated history queue) must not hold the turn open forever.
_HISTORY_RECEIPT_WAIT_SECONDS = 30.0


async def _await_history_receipt(completion_receipt: Future[None]) -> None:
    """Wait for the terminal row to reach disk, bounded, without cancelling the writer.

    Shielded: cancelling this wait must not cancel the writer's receipt. A wait that times
    out leaves the receipt to resolve on its own and lets the turn finish.
    """

    try:
        await asyncio.wait_for(
            asyncio.shield(asyncio.wrap_future(completion_receipt)),
            timeout=_HISTORY_RECEIPT_WAIT_SECONDS,
        )
    except TimeoutError:
        logger.warning(
            "history completion receipt not confirmed within %.0fs",
            _HISTORY_RECEIPT_WAIT_SECONDS,
        )


def _announce_durable_completion(
    session_id: str,
    request_id: str,
    completion_receipt: Future[None],
) -> None:
    """Tell the gateway once the request's terminal row is on disk.

    A gateway that stopped waiting for the request (cancel, transport error)
    has no other way to learn when AgentServer finishes unwinding it.
    """

    loop = asyncio.get_running_loop()

    def announce() -> None:
        task = loop.create_task(WebSocketGatewayPushTransport().send_push({
            "channel_id": "",
            "session_id": session_id,
            "request_id": request_id,
            "payload": {"event_type": SESSION_REQUEST_COMPLETED_EVENT},
        }))
        _COMPLETION_ANNOUNCEMENTS.add(task)
        task.add_done_callback(_COMPLETION_ANNOUNCEMENTS.discard)
        from jiuwenswarm.server.runtime.recommendation_host import (
            active_recommendation_host,
        )

        host = active_recommendation_host()
        if host is not None:
            try:
                host.on_chat_completed(session_id, request_id)
            except Exception:  # noqa: BLE001 - replenishment must not block the receipt
                logger.warning(
                    "topic replenishment after completion failed: session_id=%s",
                    session_id,
                    exc_info=True,
                )

    # Observe the receipt with a done callback so no cancelled waiter can
    # cancel the receipt the history writer still has to resolve.
    def on_written(receipt: Future[None]) -> None:
        if not receipt.cancelled() and receipt.exception() is None:
            loop.call_soon_threadsafe(announce)

    completion_receipt.add_done_callback(on_written)


def _complete_history_request(
    session_id: str,
    request_id: str,
    *,
    terminal_status: str = "success",
) -> Future[None] | None:
    """Persist the request boundary, then announce it to the gateway once durable."""

    completion_receipt = enqueue_history_request_completion(
        session_id,
        request_id,
        terminal_status=terminal_status,
    )
    if completion_receipt is not None:
        _announce_durable_completion(session_id, request_id, completion_receipt)
    return completion_receipt


def _history_user_content(params: Any, query: Any) -> Any:
    """返回写入历史记录的用户消息内容.

    追加补充/调整请求时，``query`` 是包装后的提示词模板，会把模型提示词暴露到
    历史记录里。这里优先使用原始用户输入 ``supplement_input`` 作为展示内容。

    进入 plan 的那一轮同理：``query`` 前面被拼了一段 <system-reminder>，历史里
    要还原成用户原文，否则重新加载会话会把提示词当成用户提问显示出来。

    Gateway 可能已把 ``@path`` 展开成 ``<file-content>`` 正文；历史只保留 ``@path``，
    避免 transcript 膨胀，也不影响当轮已发给模型的内联内容。
    """
    content: Any
    if not isinstance(params, dict):
        content = query
    elif params.get("is_supplement"):
        supplement_input = params.get("supplement_input")
        if isinstance(supplement_input, str) and supplement_input.strip():
            content = supplement_input
        else:
            content = query
    else:
        original_query = params.get(PLAN_REMINDER_ORIGINAL_QUERY_KEY)
        content = original_query if isinstance(original_query, str) else query

    if isinstance(content, str):
        return collapse_file_content_blocks(content)
    return content


def _warn_unrecognised_approval_option(
    branch: str,
    source: Any,
    request_id: Any,
    value: Any,
    outcome: str,
) -> None:
    """审批选项没认出来时留一条告警，然后才按拒绝兜底。

    兜底成拒绝是对的：认不出来就不该放行。但在此之前它是静默的——用户点了同意，
    工具被拒，现场只剩一句用户看不到的 feedback，排查时无从下手。选项文案是跨端
    约定，任何一端改了字面量都会以"用户拒绝"的形式出现，因此这条告警要带上原始
    取值和落到哪个分支。

    取值为空是渲染端的"取消"（TUI 无拒绝项时按 Esc 即回传空串），属于正常路径，
    不是解析失败，不告警。
    """
    if not normalize_option_value(value):
        return
    logger.warning(
        "[JiuWenSwarm] %s unrecognised approval option: source=%s request_id=%s "
        "value=%r outcome=%s. The answer is refused because it could not be decoded, "
        "not because the user declined; check that the option vocabulary in "
        "permission_options matches what the channel sends.",
        branch,
        source,
        request_id,
        value,
        outcome,
    )


def is_external_user_authored_dispatch(
    params: Any,
    *,
    channel_id: Any = "",
    request_method: Any = None,
    metadata: Any = None,
) -> bool:
    """Return whether Host ingress proved an external user-authored dispatch."""

    if not isinstance(params, dict):
        return False
    # Scheduled Heartbeats reuse the original channel, including web. Inspect
    # each ingress container separately so merging metadata cannot erase a marker.
    for container in (params, metadata, params.get("metadata")):
        if isinstance(container, dict) and isinstance(
            container.get(SESSION_MESSAGE_INTERNAL_KEY), dict
        ):
            return False
        automation = container.get("automation") if isinstance(container, dict) else None
        if isinstance(automation, dict) and str(automation.get("kind") or "").strip().lower() == "heartbeat":
            return False
    if params.get("log_as_user") is False:
        return False
    if params.get("attach_goal") is True:
        return False
    if is_interrupt_resume_payload(params):
        return False
    if request_method == ReqMethod.COMMAND_GOAL:
        return False
    if str(channel_id or "").strip().lower() in {"cron", "heartbeat"}:
        return False
    return not str(params.get("source") or "").strip()


def _person_drove_turn(request: AgentRequest, *, is_team_mode: bool) -> bool:
    """The person asked for this turn: a message they sent, or their answer to the agent's question.

    Background recommendation, team members, Heartbeat, cron and another Session's Agent start
    turns the person did not ask for (topic spec D4).
    """
    if is_team_mode or _session_message_owns_completion(request):
        return False
    if is_interrupt_resume_payload(request.params):
        return True
    return is_external_user_authored_dispatch(
        request.params, channel_id=request.channel_id, request_method=request.req_method, metadata=request.metadata,
    )


async def _check_user_input_guard(adapter: Any, request: AgentRequest, query: Any) -> None:
    """Ask the adapter to reject one input that cannot fit its model window.

    Runs before the user turn is written to history, so a rejected message is
    never restored into the context on the next session warmup. Adapters that
    do not implement the gate (for example external harnesses) are unaffected.

    Only :class:`InputTooLongError` propagates. Any other failure is logged
    and ignored: this gate is an optimization, never a new failure mode.
    """
    checker = getattr(adapter, "check_user_input_guard", None)
    if not callable(checker):
        return
    try:
        result = checker(request, query)
        # Adapters currently implement this as a coroutine; accept a sync
        # implementation too so an extension cannot silently bypass the gate.
        if inspect.isawaitable(result):
            await result
    except InputTooLongError:
        raise
    except Exception:  # noqa: BLE001 - the gate must never break a request
        logger.warning(
            "[JiuWenSwarm] input guard check failed; continuing request",
            exc_info=True,
        )


def _should_record_user_history(params: Any) -> bool:
    # History visibility is not permission authority: retain Heartbeat turns.
    if not isinstance(params, dict):
        return True
    if params.get("log_as_user") is False:
        return False
    # Second-step goal attach is host control traffic, not a user utterance.
    if params.get("attach_goal") is True:
        return False
    # An attach-only subscription submits no input at all; a record here would
    # leave a dangling user turn that makes the frontend wait forever.
    if params.get(TEAM_ATTACH_ONLY_PARAM) is True:
        return False
    if is_interrupt_resume_payload(params):
        return False
    return str(params.get("source") or "") != "proactive_recommendation"


def _workspace_quota_exceeded_payload(*, stream: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": "WORKSPACE_QUOTA_EXCEEDED",
        "code": "WORKSPACE_QUOTA_EXCEEDED",
        "detail": "WORKSPACE_QUOTA_EXCEEDED",
    }
    if stream:
        payload["event_type"] = "chat.error"
    return payload


async def _reload_workspace_quota_policies_if_enabled() -> None:
    """Chat 入口刷新策略缓存；身份由 ``bind_request_tenant`` 信封覆盖整轮请求。"""
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        is_workspace_quota_enabled,
    )

    if not is_workspace_quota_enabled():
        return
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )

    await reload_quota_policies_from_gateway_db()


def _is_ask_user_answer_resume(params: Any) -> bool:
    """问题澄清答案 resume：source=ask_user_interrupt 且带非空 answers 数组。

    这类 resume 被 _should_record_user_history 排除（不写 user 消息），但答案需要
    单独以 chat.ask_user_answer assistant 记录落盘，刷新后才能回显。
    """
    if not isinstance(params, dict):
        return False
    if str(params.get("source") or "").strip() != "ask_user_interrupt":
        return False
    answers = params.get("answers")
    return isinstance(answers, list) and bool(answers)


_GOAL_STREAM_TERMINAL_STATUSES = frozenset({"paused", "completed", "blocked"})


def _goal_stream_terminal_state(
    event_type: str,
    payload: dict[str, Any],
) -> bool | None:
    """Return the latest explicit Goal lifecycle state carried by an event.

    ``None`` means the event is not a usable Goal lifecycle declaration.  A
    missing Goal on a Goal event means it was cleared and therefore settled.
    """
    if event_type not in {"goal.snapshot", "goal.updated"}:
        return None
    if "goal" not in payload:
        return None
    goal = payload.get("goal")
    if goal is None:
        return True
    if not isinstance(goal, dict):
        return None
    status = str(goal.get("status") or "").strip().lower()
    if status == "active":
        return False
    if status in _GOAL_STREAM_TERMINAL_STATUSES:
        return True
    return None


def _goal_stream_identity(payload: dict[str, Any]) -> tuple[str | None, int | None]:
    """Return the logical Goal identity carried by a Goal lifecycle event."""
    goal = payload.get("goal")
    if not isinstance(goal, dict):
        return None, None
    goal_id = str(goal.get("goal_id") or "").strip() or None
    revision = goal.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        revision = None
    return goal_id, revision


def _goal_stream_session_adapter(adapter: Any, session_id: str) -> Any | None:
    """Resolve the already-created session adapter without creating a new one."""
    if getattr(adapter, "_is_session_scoped_adapter", False):
        parent_session_id = getattr(adapter, "_parent_session_id", None)
        normalize_session_id = getattr(adapter, "_session_adapter_key", None)
        if parent_session_id is not None and callable(normalize_session_id):
            if normalize_session_id(parent_session_id) != normalize_session_id(session_id):
                return None
        return adapter
    get_cached_adapter = getattr(adapter, "_get_cached_session_adapter", None)
    if not callable(get_cached_adapter):
        return None
    try:
        return get_cached_adapter(session_id)
    except Exception:
        logger.debug(
            "[Goal] failed to resolve session adapter before Web settlement",
            exc_info=True,
        )
        return None


def _current_goal_stream_terminal_snapshot(
    adapter: Any,
    session_id: str,
) -> tuple[bool | None, str | None, int | None]:
    """Read the current Goal state and identity without guessing on failures.

    The stream-local terminal event is necessary but not sufficient: another
    request may resume or replace the Goal while the old stream is unwinding.
    Re-read the session adapter's lock-free Goal snapshot at the send boundary
    so an old terminal can never close a currently ACTIVE Goal.
    """
    target_adapter = _goal_stream_session_adapter(adapter, session_id)
    if target_adapter is None:
        return None, None, None
    instance = getattr(target_adapter, "_instance", None)
    manager = getattr(instance, "goal_manager", None)
    if manager is None:
        return None, None, None
    try:
        peek = getattr(manager, "peek", None)
        record = peek() if callable(peek) else manager.get_store().load()
    except Exception:
        logger.debug(
            "[Goal] failed to verify current Goal state before Web settlement",
            exc_info=True,
        )
        return None, None, None
    if record is None:
        return True, None, None
    goal_id = str(getattr(record, "goal_id", None) or "").strip() or None
    revision = getattr(record, "revision", None)
    if not isinstance(revision, int) or isinstance(revision, bool):
        revision = None
    status = getattr(record, "status", None)
    status_value = str(getattr(status, "value", status) or "").strip().lower()
    if status_value == "active":
        return False, goal_id, revision
    if status_value in _GOAL_STREAM_TERMINAL_STATUSES:
        return True, goal_id, revision
    return None, goal_id, revision


def _current_goal_stream_terminal_state(adapter: Any, session_id: str) -> bool | None:
    """Compatibility wrapper returning only the live terminal state."""
    terminal_state, _, _ = _current_goal_stream_terminal_snapshot(adapter, session_id)
    return terminal_state


def _goal_stream_terminal_identity_matches(
    stream_goal_id: str | None,
    stream_goal_revision: int | None,
    current_goal_id: str | None,
    current_goal_revision: int | None,
) -> bool:
    """Return whether a stream terminal still belongs to the live logical Goal."""
    if not stream_goal_id:
        return False
    if current_goal_id is None:
        # A cleared store has no identity; the last non-null stream identity is
        # carried in the terminal marker so the Web client can verify the clear.
        return True
    return (
        current_goal_id == stream_goal_id
        and current_goal_revision == stream_goal_revision
    )


def _web_goal_stream_terminal_chunks(
    request: AgentRequest,
    session_id: str,
    terminal_state: bool | None,
    *,
    goal: dict[str, Any] | None,
    goal_id: str | None,
    goal_revision: int | None,
) -> tuple[AgentResponseChunk, ...]:
    """Build Web Goal settlement plus the normal processing-status fallback.

    ``goal.updated`` is the authoritative Goal-only terminal.  It is preserved
    in full by the pinned Gateway and is not subject to the Gateway's sibling
    ``processing=false`` suppression.  The status frame is still emitted so
    the normal path also clears Gateway-side busy state when no sibling blocks
    it.
    """
    params = request.params if isinstance(request.params, dict) else {}
    action = str(params.get("action") or "get").strip().lower()
    mode = str(params.get("mode") or "").strip().lower()
    if (
        request.req_method != ReqMethod.COMMAND_GOAL
        or str(request.channel_id or "").strip().lower() != "web"
    ):
        return ()
    if bool(params.get("team")) or is_team_runtime_mode(mode):
        return ()
    if action not in {"set", "resume"}:
        return ()
    if terminal_state is not True or not goal_id:
        return ()
    terminal_payload: dict[str, Any] = {
        "event_type": "goal.updated",
        "session_id": session_id,
        "request_id": request.request_id,
        "goal": goal,
        "goal_id": goal_id,
        "is_processing": False,
        "is_complete": True,
        "goal_stream_terminal": True,
    }
    if goal_revision is not None:
        terminal_payload["goal_revision"] = goal_revision
    status_payload = {
        **terminal_payload,
        "event_type": "chat.processing_status",
    }
    return (
        AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=terminal_payload,
            is_complete=False,
        ),
        AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=status_payload,
            is_complete=False,
        ),
    )


async def _team_preflight_failure_chunks(
    request_id: str,
    channel_id: str | None,
    session_id: str,
    exc: Exception,
) -> AsyncIterator[AgentResponseChunk]:
    """Report a Team turn rejected before it reached the team runtime.

    The persistent leader stream of an earlier round keeps the Gateway from
    sending its fallback ``processing=false`` for this request, so when no Team
    work remains to settle the Session the terminal status is sent here.
    """
    from jiuwenswarm.agents.harness.team.team_manager import team_session_has_active_work
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

    logger.warning(
        "[JiuWenSwarm] Team turn rejected before dispatch: session_id=%s request_id=%s error=%s",
        session_id,
        request_id,
        exc,
    )
    if not isinstance(exc, HistoryReplayError):
        yield AgentResponseChunk(
            request_id=request_id,
            channel_id=channel_id,
            payload={"event_type": "chat.error", "error": mask_sensitive(str(exc))},
            is_complete=False,
        )
    if not team_session_has_active_work(session_id):
        yield AgentResponseChunk(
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
    if isinstance(exc, HistoryReplayError):
        # RuntimeEvent.error carries the machine-readable recovery code.
        raise exc
    yield AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload=None,
        is_complete=True,
    )


async def _persist_ask_user_answer_history(
    request: AgentRequest,
    session_id: str,
    params: dict[str, Any],
) -> None:
    """Persist an answered question under the original question request ID."""
    if not _is_ask_user_answer_resume(params):
        return
    answer_request_id = str(params.get("request_id") or "").strip()
    if not answer_request_id:
        return

    from .sensitive_answers import redact_sensitive_answers

    await _run_history_io(
        append_history_record,
        session_id=session_id,
        request_id=answer_request_id,
        channel_id=request.channel_id,
        role="assistant",
        event_type="chat.ask_user_answer",
        content="",
        timestamp=time.time(),
        extra={
            "request_id": answer_request_id,
            "source": "ask_user_interrupt",
            "answers": redact_sensitive_answers(params["answers"]),
        },
        mode=params.get("mode", "unknown"),
    )


def _swarmflow_question_text(session_id: str, interaction_id: str) -> str:
    """Return the recorded question text of a workflow human turn.

    The reply request carries only correlation ids, so the question a person
    answered is recovered from its own ``chat.ask_user_question`` record; an
    empty string means the question could not be recovered.
    """
    from jiuwenswarm.server.runtime.session.session_history import (
        flush_history_writes,
        load_history_records,
    )

    flush_history_writes()
    for record in reversed(load_history_records(session_id)):
        if record.get("event_type") != "chat.ask_user_question":
            continue
        if str(record.get("request_id") or "") != interaction_id:
            continue
        questions = record.get("questions")
        if isinstance(questions, list) and questions and isinstance(questions[0], dict):
            return str(questions[0].get("question") or "")
    return ""


async def _persist_swarmflow_answer_history(
    request: AgentRequest,
    session_id: str,
    response: AgentResponse,
) -> None:
    """Persist a workflow human turn's answer under its question's request ID.

    Regular clarifications record ``chat.ask_user_answer`` on their answer path;
    ``chat.swarmflow_reply`` hands the reply straight to the Team, so without this
    the question keeps a history entry with no answer beside it. The answer is
    redacted with the question's own text so credential inputs mask the same way
    regular clarifications do; a question that cannot be recovered masks the
    typed answer as a precaution.
    """
    payload = response.payload if isinstance(response.payload, dict) else {}
    request_id = str(payload.get("interaction_id") or "").strip()
    params = request.params if isinstance(request.params, dict) else {}
    answer = str(params.get("answer") or "")
    if not request_id or not (answer or params.get("skip")):
        return
    from .sensitive_answers import redact_sensitive_answers, redact_unverified_answers

    question = await _run_history_io(_swarmflow_question_text, session_id, request_id)
    answers = [{"question": question, "selected_options": [], "custom_input": answer}]
    answers = (
        redact_sensitive_answers(answers)
        if question
        else redact_unverified_answers(answers)
    )
    await _run_history_io(
        append_history_record,
        session_id=session_id,
        request_id=request_id,
        channel_id=request.channel_id,
        role="assistant",
        event_type="chat.ask_user_answer",
        content="",
        timestamp=time.time(),
        extra={
            "request_id": request_id,
            "source": "swarmflow_human",
            "answers": answers,
            **({"skipped": True} if params.get("skip") else {}),
        },
        mode=params.get("mode", "unknown"),
    )


def _resolve_final_record_timestamp(
    *,
    event_type: str,
    segment_started_at: float | None,
    extra_fields: dict[str, Any] | None,
) -> float:
    """chat.final 落盘用「气泡出现的时刻」，收尾时刻另存 completed_at。"""
    completed_at = time.time()
    if event_type in ("chat.llm_call_start", "chat.usage_metadata"):
        # Anchor the call-start marker and the usage card to the call's start
        # so they render before the response text (chat.final). chat.llm_call_end
        # keeps its REAL completion timestamp.
        if isinstance(extra_fields, dict):
            start_ts = extra_fields.get("llm_start_ts")
            if isinstance(start_ts, (int, float)) and 0 < start_ts <= completed_at:
                return float(start_ts)
        return completed_at
    if event_type != "chat.final" or not segment_started_at:
        return completed_at
    if segment_started_at >= completed_at:
        return completed_at
    if isinstance(extra_fields, dict):
        extra_fields.setdefault("completed_at", completed_at)
    return segment_started_at


async def persist_cancelled_llm_usage(
    chunk: AgentResponseChunk, *, request: AgentRequest, session_id: str,
) -> None:
    """Preserve an accepted usage event when its output consumer has closed."""
    if skips_process_history("chat.usage_metadata"):
        return
    payload = chunk.payload
    extra = {key: value for key, value in payload.items() if key not in ("event_type", "content")}
    params = request.params if isinstance(request.params, dict) else {}
    extra = with_cross_session_history_metadata(
        _with_heartbeat_history_metadata(
            _with_web_agent_template_metadata(
                extra, params, request.channel_id, event_type="chat.usage_metadata", payload=payload,
            ), params,
        ), _cross_session_marker_from_params(params),
    ) or {}
    timestamp = resolve_final_record_timestamp(
        event_type="chat.usage_metadata", segment_started_at=None, extra_fields=extra,
    )
    await _run_history_io(
        append_history_record, session_id=session_id, request_id=request.request_id,
        channel_id=request.channel_id, role="assistant", event_type="chat.usage_metadata",
        content="", timestamp=timestamp, extra=extra, mode=params.get("mode", "unknown"),
    )


def _history_media_string(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _history_media_size(item: dict[str, Any]) -> int | float | None:
    for key in ("size_bytes", "sizeBytes"):
        value = item.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            return value
    return None


def _history_media_record(value: Any, *, default_type: str = "image") -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None

    path = _history_media_string(value, "path")
    url = _history_media_string(value, "url")
    if not path and not url:
        return None

    media_type = _history_media_string(value, "type") or default_type
    filename = _history_media_string(value, "filename", "name") or (
        Path(path).name if path else "image"
    )
    mime_type = _history_media_string(value, "mime_type", "mimeType")
    size = _history_media_size(value)
    # The composer draft's own id (session.assets.register's idempotency key, see
    # session_assets.py): without it surviving a history reload, a historical
    # message's attachment can only be matched back to the session asset it
    # created by path alone -- ambiguous once the same path legitimately backs
    # more than one asset (a deliberate re-attach), see
    # resolveAssetDisplayNames (assetReferences.ts).
    client_id = _history_media_string(value, "clientId", "client_id")

    record: dict[str, Any] = {
        "type": media_type,
        "filename": filename,
    }
    if mime_type:
        record["mime_type"] = mime_type
    if path:
        record["path"] = path
    if url:
        record["url"] = url
    if size is not None:
        record["size_bytes"] = size
    if client_id:
        record["client_id"] = client_id
    return record


def _with_heartbeat_history_metadata(
    extra: dict[str, Any] | None,
    params: Any,
) -> dict[str, Any] | None:
    """Persist the public Heartbeat marker in the same shape Web events use."""
    result = dict(extra or {})
    if not isinstance(params, dict):
        return result or None
    automation = params.get("automation")
    if not isinstance(automation, dict) or automation.get("kind") != "heartbeat":
        return result or None

    # Some event payloads may already contain metadata.  Preserve it while
    # ensuring restored history exposes ``metadata.automation`` just like the
    # live Web stream.
    metadata = (
        dict(result.get("metadata"))
        if isinstance(result.get("metadata"), dict)
        else {}
    )
    metadata["automation"] = dict(automation)
    result["metadata"] = metadata
    # Do not retain a second top-level copy added by generic parameter merging.
    result.pop("automation", None)
    return result


def _history_user_extra(params: Any) -> dict[str, Any] | None:
    """Extract media/files/skills from ``params`` for the history extra.

    Image attachments and uploaded files are scoped to the *current turn* only
    so they are visible in the UI history but do not leak into later prompt
    contexts.  Skills, on the other hand, are persisted without a scope.

    Input and assistance origins describe how the person composed the message,
    so a turn another Session's Agent or a Heartbeat started carries none.
    """
    if not isinstance(params, dict):
        return None

    extra = with_cross_session_history_metadata(
        None, _cross_session_marker_from_params(params)
    ) or {}
    automation = params.get("automation")
    typed_by_person = "message_origin" not in extra and not (
        isinstance(automation, dict) and automation.get("kind") == "heartbeat"
    )
    input_origin = str(params.get("input_origin") or "").strip()
    if input_origin not in {
        "manual_free_text",
        "starter_click",
        "default_reply",
        "tab_suggestion",
        "prompt_suggestion",
        "pasted_or_unknown",
    }:
        input_origin = "pasted_or_unknown"
    assistance_origin = str(params.get("assistance_origin") or "").strip()
    if assistance_origin not in {
        "none",
        "starter_click",
        "default_reply",
        "tab_suggestion",
        "prompt_suggestion",
        "unknown",
    }:
        assistance_origin = "unknown"
    if typed_by_person:
        extra["input_origin"] = input_origin
        extra["assistance_origin"] = assistance_origin
    topic_starter = params.get("topic_starter")
    _field_items = (
        "manifest_id",
        "generation_batch_id",
        "exposure_id",
        "card_revision_id",
        "context_scope",
    )
    _condition = (
        typed_by_person
        and input_origin == "starter_click"
        and assistance_origin == "starter_click"
        and isinstance(topic_starter, dict)
        and set(topic_starter)
        == {
            "manifest_id",
            "generation_batch_id",
            "exposure_id",
            "card_revision_id",
            "context_scope",
            "project_id",
        }
        and all(
            isinstance(topic_starter.get(field), str)
            and bool(str(topic_starter[field]).strip())
            for field in _field_items
        )
        and (
            topic_starter.get("project_id") is None
            or (
                isinstance(topic_starter.get("project_id"), str)
                and bool(str(topic_starter["project_id"]).strip())
            )
        )
    )
    if (
        _condition
    ):
        from jiuwenswarm.agents.harness.common.recommendation.topic_product import (
            scope_for_project,
        )

        scope = str(topic_starter["context_scope"])
        project_id = topic_starter.get("project_id")
        scope_matches = (scope == "global_new_chat" and project_id is None) or (
            isinstance(project_id, str) and scope == scope_for_project(project_id)
        )
        if scope_matches:
            extra["topic_starter"] = dict(topic_starter)
    prompt_suggestion = params.get("prompt_suggestion")
    # The in-conversation suggestion the person accepted, sent as it was or edited.
    _condition2 = (
        typed_by_person
        and input_origin == "prompt_suggestion"
        and assistance_origin == "prompt_suggestion"
        and isinstance(prompt_suggestion, dict)
        and set(prompt_suggestion) == {"suggestion_id", "edited"}
        and isinstance(prompt_suggestion["suggestion_id"], str)
        and bool(prompt_suggestion["suggestion_id"].strip())
        and isinstance(prompt_suggestion["edited"], bool)
    )
    if (
        _condition2
    ):
        extra["prompt_suggestion"] = dict(prompt_suggestion)
    raw_media_items = params.get("media_items")
    if isinstance(raw_media_items, list):
        media_items: list[dict[str, Any]] = []
        for raw_item in raw_media_items:
            item = _history_media_record(raw_item)
            if item is not None:
                media_items.append(item)
        if media_items:
            extra["media_items"] = {
                "items": media_items,
                "scope": "current_turn",
            }

    raw_files = params.get("files")
    if isinstance(raw_files, dict):
        files: dict[str, Any] = {}
        uploaded_images = raw_files.get("uploaded_images")
        if isinstance(uploaded_images, list):
            image_items: list[dict[str, Any]] = []
            for raw_item in uploaded_images:
                item = _history_media_record(raw_item, default_type="image")
                if item is not None:
                    image_items.append(item)
            if image_items:
                files["uploaded_images"] = {
                    "items": image_items,
                    "scope": "current_turn",
                }
        if files:
            extra["files"] = files

    raw_skills = params.get("skills")
    if isinstance(raw_skills, list):
        skills = [s.strip() for s in raw_skills if isinstance(s, str) and s.strip()]
        if skills:
            extra["skills"] = skills

    return _with_heartbeat_history_metadata(extra, params)


def _cross_session_marker_from_params(params: Any) -> Any:
    """Extract the internal cross-Session marker from request params."""
    if not isinstance(params, dict):
        return None
    return params.get(SESSION_MESSAGE_INTERNAL_KEY)


async def _revoke_template_memory(template: str) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_memory_members import revoke_expert_template_memory

    try:
        await revoke_expert_template_memory(template)
    except Exception:
        logger.exception("Could not revoke collective memory membership for expert template %s", template)


def _web_agent_template_name(params: Any, channel_id: Any) -> str | None:
    """Return the explicitly selected Agent id for a Web single-Agent turn."""
    if str(channel_id or "").strip().lower() != "web":
        return None
    if not isinstance(params, dict):
        return None
    mode = str(params.get("mode") or "").strip().lower()
    if mode == "auto_harness" or is_team_params(params):
        return None
    value = params.get("agent_template_name")
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _with_web_agent_template_metadata(
    extra: dict[str, Any] | None,
    params: Any,
    channel_id: Any,
    *,
    event_type: str | None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach the selected Agent id without changing non-Web event semantics."""
    result = dict(extra or {})
    if event_type not in {"chat.delta", "chat.final", "chat.reasoning", "chat.tool_call"}:
        return result
    if isinstance(payload, dict) and (
        payload.get("slash_command")
        or payload.get("source") in {"proactive_recommendation", "session_task_summary"}
    ):
        return result
    if isinstance(params, dict) and (
        params.get("slash_command")
        or params.get("source") in {"proactive_recommendation", "session_task_summary"}
    ):
        return result
    for candidate in (payload, params):
        if not isinstance(candidate, dict):
            continue
        automation = candidate.get("automation")
        if isinstance(automation, dict) and automation.get("kind") == "heartbeat":
            return result
    agent_template_name = _web_agent_template_name(params, channel_id)
    if agent_template_name:
        result["agent_template_name"] = agent_template_name
    return result


def _with_web_agent_template_payload(
    payload: dict[str, Any] | None,
    params: Any,
    channel_id: Any,
    *,
    event_type: str | None = None,
) -> dict[str, Any] | None:
    """Copy a Web assistant payload with its request-scoped Agent identity."""
    if not isinstance(payload, dict):
        return payload
    resolved_event_type = event_type or payload.get("event_type")
    if not isinstance(resolved_event_type, str):
        return payload
    metadata = _with_web_agent_template_metadata(
        None,
        params,
        channel_id,
        event_type=resolved_event_type,
        payload=payload,
    )
    agent_template_name = metadata.get("agent_template_name")
    if not agent_template_name:
        return payload
    return {**payload, "agent_template_name": agent_template_name}


def _starter_interaction_context(params: Any, query: Any) -> str:
    lineage = (_history_user_extra(params) or {}).get("topic_starter")
    if not lineage:
        return ""
    from jiuwenswarm.agents.harness.common.recommendation.topic_product import (
        find_exact_terminal_card,
    )
    from jiuwenswarm.agents.harness.common.recommendation.topic_starter import (
        TopicStarterStore,
    )
    database = get_agent_workspace_dir() / "recommendation.db"
    if not database.exists():
        return ""
    card = find_exact_terminal_card(
        TopicStarterStore(database),
        **{key: value for key, value in lineage.items() if key != "exposure_id"},
    )
    if card is None or card.get("prompt") != query:
        return ""
    evidence = card.get("evidence_bundle") or {}
    # The clicked answer is scoped to the card's own evidence. Earlier source
    # conversations are deliberately not read back: the click path must not pay
    # for a history scan, and the user's earlier constraints are not inherited.
    return (
        "Answer the clicked question using the stored topic context below. "
        "No modification forbids writes, not inspection or read-only checks. "
        "Explanation only asks for proposed steps rather than execution. It permits "
        "reading relevant files; running a disposable sample requires the user's explicit "
        "request for execution or operational verification.\n"
        "The clicked question is the answer scope; stored context must not add a request "
        "or premise. When the question takes an effect, cause or pattern for granted, that is the first "
        "claim to support: say whether it holds, holds only under stated conditions, or "
        "is not supported, and answer from there instead of explaining an effect you have "
        "not established. Every claim the answer "
        "relies on for it (what a command or query does, a quantity, a cause, or which "
        "of two cases is larger, longer or earlier) needs support you name in the "
        "reply: when the user explicitly requested execution or operational verification, "
        "a result you observed by running a disposable sample; or a short calculation "
        "from an established formula; or a page fetched "
        "during this reply that states that claim for the same case; quotation marks are "
        "only for words that page contains. A page about a neighbouring "
        "quantity, period or condition, a search snippet, or a page you could not "
        "fetch does not support it. Leave out a claim without such support or state "
        "it as unverified together with what would settle it. Distinguish established "
        "mechanisms from hypotheses and context-dependent exceptions.\n"
        "Separate source facts, observed tool results and proposed steps. A source_url "
        "beginning with project:// or profile:// names the stored record shown in "
        "source_context, not a file to look for. If a document "
        "or file is missing, state what is unknown; do not search outside the project "
        "or infer its runtime, required versions, dependencies or data structure from "
        "the topic alone. Explain what information would resolve the missing fact. "
        "Do not fill unknown requirements with example version numbers or unrelated "
        "toolchains; use the project's documented requirement or leave it unknown. "
        "For an explanation-only request, give concise steps with their prerequisites "
        "and the result each should produce, marking every step you did not run as "
        "not executed.\n"
        "When the user explicitly asks for execution or operational verification, run "
        "the needed commands, queries or code on a newly allocated disposable sample "
        "with known contents, preserving the user's files, and mark any step you could "
        "not run as not executed. Explanation, comparison and proposed-method questions "
        "do not themselves ask you to run a sample or create files. An explicit "
        "restriction not to run commands also applies to disposable samples. "
        "Never present output you did not observe. Check the actual result "
        "against those contents, not just the exit status. Test the claimed property: "
        "read-only access requires a rejected write through the same connection; "
        "unchanged contents require a full before/after comparison. Neither a file "
        "listing nor successful reads prove permissions, locks or backup completeness. "
        "Inspect a database's actual schema before referring to tables or columns. "
        "Describe only the exact tested procedure as verified, identify the sample, "
        "and keep all unexecuted commands and the user's own files explicitly unverified.\n"
        + json.dumps({
            "category": card.get("category"),
            "source_url": evidence.get("source_url"),
            "published_at": evidence.get("published_at"),
            "source_context": evidence.get("exact_spans") or evidence.get("content_boundary"),
            "publication_date_provenance": evidence.get("publication_date_provenance"),
        }, ensure_ascii=False)
    )


def _compact_stats_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    for key in ("status", "phase", "processor", "model", "before", "after", "saved", "duration_ms"):
        if key in payload:
            stats[key] = payload.get(key)
    return stats


def _is_successful_compaction_payload(payload: dict[str, Any]) -> bool:
    if payload.get("error"):
        return False
    status = str(payload.get("status") or "").strip().lower()
    return status not in {"error", "failed", "skipped"}


def _append_compact_history_from_payload(
    *,
    payload: dict[str, Any],
    session_id: str,
    request_id: str,
    channel_id: str,
    mode: str,
) -> None:
    summary_text = str(payload.get("compact_summary") or "").strip()
    if not summary_text or not _is_successful_compaction_payload(payload):
        return
    append_compact_history_records(
        session_id=session_id,
        request_id=request_id,
        channel_id=channel_id,
        summary=summary_text,
        timestamp=time.time(),
        trigger="auto",
        stats=_compact_stats_from_payload(payload),
        mode=mode,
    )


def _contains_a2ui_marker(value: Any) -> bool:
    return isinstance(value, str) and should_finalize_a2ui_content(value)


_A2UI_STREAM_PROBE_WINDOW = 512
_A2UI_STREAM_PARTIAL_MARKERS = (
    "<a2ui-json>",
    "beginRendering",
    "surfaceUpdate",
    "dataModelUpdate",
    "deleteSurface",
)
_A2UI_PENDING_RENDER_DELTA = "<a2ui-json>\n"


def _make_a2ui_pending_render_chunk(*, request_id: str, channel_id: str) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload={"event_type": "chat.delta", "content": _A2UI_PENDING_RENDER_DELTA},
        is_complete=False,
    )


def _make_a2ui_final_chunk(
        *,
        request_id: str,
        channel_id: str,
        session_id: str,
        content: str,
) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload={
            "event_type": "chat.final",
            "session_id": session_id,
            "content": content,
        },
        is_complete=False,
    )


def _should_defer_a2ui_processing_status(
        *,
        suppress_a2ui_stream: bool,
        event_type: str,
        payload: dict[str, Any],
) -> bool:
    return (
        suppress_a2ui_stream
        and event_type == "chat.processing_status"
        and payload.get("is_processing") is False
    )


def _normalize_nested_stream_chunk(
        chunk: AgentResponseChunk,
) -> AgentResponseChunk | None:
    """Keep the facade stream open until its post-processing has finished."""
    if not chunk.is_complete:
        return chunk
    payload = chunk.payload
    if payload is None:
        return None
    if (
        isinstance(payload, dict)
        and payload.get("is_complete") is True
        and set(payload) == {"is_complete"}
    ):
        return None
    return replace(chunk, is_complete=False)


def _extend_a2ui_stream_probe(previous: str, content: str) -> str:
    probe = f"{previous}{content}"
    if len(probe) <= _A2UI_STREAM_PROBE_WINDOW:
        return probe
    return probe[-_A2UI_STREAM_PROBE_WINDOW:]


def _looks_like_partial_a2ui_marker(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    tail = value[-_A2UI_STREAM_PROBE_WINDOW:]
    recent_lines = tail.splitlines()[-3:] or [tail]
    for line in recent_lines:
        candidate = line.strip().lstrip("[{,").strip().lstrip('"')
        match = re.match(r"<?[A-Za-z][A-Za-z0-9_-]*>?", candidate)
        if match is None:
            continue
        token = match.group(0)
        if len(token) < 2:
            continue
        rest = candidate[len(token):].strip()
        if rest and not any(marker.startswith(token + rest) for marker in _A2UI_STREAM_PARTIAL_MARKERS):
            continue
        if any(marker.startswith(token) and token != marker for marker in _A2UI_STREAM_PARTIAL_MARKERS):
            return True
    return False


def _stream_probe_has_a2ui_marker(value: Any) -> bool:
    return _contains_a2ui_marker(value) or _looks_like_partial_a2ui_marker(value)


def _should_probe_a2ui_stream(*, is_team_mode: bool) -> bool:
    """Use request-wide buffering only for streams with a finite boundary."""
    return not is_team_mode


_A2UI_STREAM_PROTOCOL_START_RE = re.compile(
    r"(?im)^(?P<marker>[ \t]*(?:[\[{,][ \t]*)*\"?"
    r"(?:beginRendering|surfaceUpdate|dataModelUpdate|deleteSurface)\"?[ \t]*(?::|$))"
)


def _recent_line_offsets(value: str) -> list[tuple[int, str]]:
    if not value:
        return []
    lines = value.splitlines(keepends=True)
    start = 0
    offsets: list[tuple[int, str]] = []
    for line in lines:
        offsets.append((start, line))
        start += len(line)
    if value.endswith("\n"):
        offsets.append((len(value), ""))
    return offsets[-3:] or [(0, value)]


def _a2ui_marker_start(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None

    tag_index = value.find("<a2ui-json")
    protocol_match = _A2UI_STREAM_PROTOCOL_START_RE.search(value)
    protocol_index = protocol_match.start("marker") if protocol_match is not None else -1
    indexes = [index for index in (tag_index, protocol_index) if index >= 0]
    if indexes:
        return min(indexes)

    for line_start, line in _recent_line_offsets(value):
        stripped_line = line.strip()
        if not stripped_line:
            continue
        leading = len(line) - len(line.lstrip())
        candidate = stripped_line.lstrip("[{,").strip().lstrip('"')
        match = re.match(r"<?[A-Za-z][A-Za-z0-9_-]*>?", candidate)
        if match is None:
            continue
        token = match.group(0)
        if len(token) < 2:
            continue
        rest = candidate[len(token):].strip()
        if rest and not any(marker.startswith(token + rest) for marker in _A2UI_STREAM_PARTIAL_MARKERS):
            continue
        if any(marker.startswith(token) and token != marker for marker in _A2UI_STREAM_PARTIAL_MARKERS):
            return line_start + leading
    return None


def _split_a2ui_stream_content(previous_probe: str, content: str) -> tuple[str, str] | None:
    combined = f"{previous_probe}{content}"
    marker_start = _a2ui_marker_start(combined)
    if marker_start is None:
        return None
    content_start = len(combined) - len(content)
    if marker_start <= content_start:
        return "", content
    split_index = marker_start - content_start
    return content[:split_index], content[split_index:]


load_dotenv_runtime(dotenv_path=get_env_file(), override=True)
apply_free_search_runtime_defaults()


def _trigger_auto_memory_extraction(
    adapter: Any,
    request: AgentRequest,
    session_id: str,
    is_stream: bool = False,
) -> None:
    """Trigger auto memory extraction after conversation ends.

    Extracted helper to avoid code duplication between process_message and process_message_stream.

    Args:
        adapter: The AgentAdapter instance (e.g., JiuwenSwarmCodeAdapter).
        request: The agent request containing project_dir.
        session_id: The session ID for context retrieval.
        is_stream: Whether this is from stream mode (for logging).
    """
    project_dir = request.params.get("project_dir") if isinstance(request.params, dict) else None

    if not project_dir:
        return

    messages = None

    # Directly read messages from session history file
    try:
        from jiuwenswarm.server.runtime.session.session_history import (
            read_session_history_records,
        )
        history_records = read_session_history_records(session_id)

        # Convert history records to message format for memory extraction
        # Each history record has: role, content, timestamp, etc.
        messages = []
        for record in history_records:
            role = record.get("role", "unknown")
            content = record.get("content", "")
            # Skip empty content
            if not content or not isinstance(content, str):
                continue
            # Create message dict in standard format
            messages.append({"role": role, "content": content})
    except Exception as e:
        logger.warning("[auto_memory] Failed to read session history: %s", e, exc_info=True)
        messages = None

    # If we successfully got messages, proceed with auto memory extraction
    if messages is None or len(messages) == 0:
        return

    # Chat requests run on a session-scoped child adapter.  The root adapter
    # deliberately has no ``_instance``, while auto-memory needs the live
    # session adapter for its model, tools, and rails.
    # Launch auto memory extraction task
    try:
        parent_agent = adapter
        get_session_adapter = getattr(adapter, "_get_cached_session_adapter", None)
        if callable(get_session_adapter):
            session_adapter = get_session_adapter(session_id)
            if session_adapter is not None:
                parent_agent = session_adapter

        asyncio.create_task(
            _execute_auto_memory_extraction(
                session_id=session_id,
                project_dir=project_dir,
                messages=messages,
                parent_agent=parent_agent,  # Pass live adapter for cache sharing
            )
        )
        mode = request.params.get("mode", "unknown") if isinstance(request.params, dict) else "unknown"
        logger.info("[auto_memory] Extraction task launched successfully for mode=%s", mode)
    except Exception as e:
        logger.error("[auto_memory] Failed to launch extraction task: %s", e, exc_info=True)


logger = logging.getLogger(__name__)


# SkillDev 请求方法集合（统一委托给 SkillDevService）
_SKILLDEV_METHODS: frozenset[ReqMethod] = frozenset(
    m for m in ReqMethod if m.value.startswith("skilldev.")
)

_SKILL_ROUTES: dict[ReqMethod, str] = {
    ReqMethod.SKILLS_LIST: "handle_skills_list",
    ReqMethod.SKILLS_INSTALLED: "handle_skills_installed",
    ReqMethod.SKILLS_GET: "handle_skills_get",
    ReqMethod.SKILLS_VERSIONS_LIST: "handle_skills_versions_list",
    ReqMethod.SKILLS_FILES_LIST: "handle_skills_files_list",
    ReqMethod.SKILLS_FILES_GET: "handle_skills_files_get",
    ReqMethod.SKILLS_REBUILD: "handle_skills_rebuild",
    ReqMethod.SKILLS_REBUILD_STATUS: "handle_skills_rebuild_status",
    ReqMethod.SKILLS_TOGGLE: "handle_skills_toggle",
    ReqMethod.SKILLS_MARKETPLACE_LIST: "handle_skills_marketplace_list",
    ReqMethod.SKILLS_INSTALL: "handle_skills_install",
    ReqMethod.SKILLS_PACK_MEMBER_INSTALL: "handle_skills_pack_member_install",
    ReqMethod.SKILLS_UNINSTALL: "handle_skills_uninstall",
    ReqMethod.SKILLS_IMPORT_LOCAL: "handle_skills_import_local",
    ReqMethod.SKILLS_IMPORT_UPLOAD: "handle_skills_import_upload",
    ReqMethod.SKILLS_CREATE_FROM_KNOWLEDGE: "handle_skills_create_from_knowledge",
    ReqMethod.SKILLS_MARKETPLACE_ADD: "handle_skills_marketplace_add",
    ReqMethod.SKILLS_MARKETPLACE_REMOVE: "handle_skills_marketplace_remove",
    ReqMethod.SKILLS_MARKETPLACE_TOGGLE: "handle_skills_marketplace_toggle",
    ReqMethod.SKILLS_ONLINE_SEARCH: "handle_skills_online_search",
    ReqMethod.SKILLS_ONLINE_SEARCH_INSTALL: "handle_skills_online_search_install",
    ReqMethod.SKILLS_SOURCE_PROVIDERS: "handle_skills_source_providers",
    ReqMethod.SKILLS_SOURCE_SEARCH: "handle_skills_source_search",
    ReqMethod.SKILLS_SOURCE_INSTALL: "handle_skills_source_install",
    ReqMethod.SKILLS_UPDATES_CHECK: "handle_skills_updates_check",
    ReqMethod.SKILLS_UPDATE: "handle_skills_update",
    ReqMethod.SKILLS_ENTERPRISE_LIST: "handle_skills_enterprise_list",
    ReqMethod.SKILLS_ENTERPRISE_INSTALL: "handle_skills_web_install",
    ReqMethod.SKILLS_ENTERPRISE_UNINSTALL: "handle_skills_web_uninstall",
    ReqMethod.SKILLS_ENTERPRISE_SOURCE_PROVIDERS: "handle_skills_source_providers",
    ReqMethod.SKILLS_ENTERPRISE_SOURCE_SEARCH: "handle_skills_source_search",
    ReqMethod.SKILLS_SKILLNET_SEARCH: "handle_skills_skillnet_search",
    ReqMethod.SKILLS_SKILLNET_INSTALL: "handle_skills_skillnet_install",
    ReqMethod.SKILLS_SKILLNET_INSTALL_STATUS: "handle_skills_skillnet_install_status",
    ReqMethod.SKILLS_SKILLNET_EVALUATE: "handle_skills_skillnet_evaluate",
    ReqMethod.SKILLS_CLAWHUB_GET_TOKEN: "handle_skills_clawhub_get_token",
    ReqMethod.SKILLS_CLAWHUB_SET_TOKEN: "handle_skills_clawhub_set_token",
    ReqMethod.SKILLS_CLAWHUB_SEARCH: "handle_skills_clawhub_search",
    ReqMethod.SKILLS_CLAWHUB_DOWNLOAD: "handle_skills_clawhub_download",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_INFO: "handle_skills_team_skills_hub_info",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_INIT: "handle_skills_team_skills_hub_init",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_VALIDATE: "handle_skills_team_skills_hub_validate",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_PACK: "handle_skills_team_skills_hub_pack",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_SEARCH: "handle_skills_team_skills_hub_search",
    ReqMethod.SKILLS_SWARMSKILLS_HUB_RECOMMEND: "handle_skills_swarm_skills_hub_recommend",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_INSTALL: "handle_skills_team_skills_hub_install",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_PUBLISH: "handle_skills_team_skills_hub_publish",
    ReqMethod.SKILLS_TEAMSKILLS_HUB_DELETE: "handle_skills_team_skills_hub_delete",
    ReqMethod.SKILLS_SWARMSKILLS_HUB_DETAIL: "handle_skills_swarm_skills_hub_detail",
    ReqMethod.SKILLS_RETRIEVAL_STATUS: "handle_skills_retrieval_status",
    ReqMethod.SKILLS_RETRIEVAL_INDEX_BUILD: "handle_skills_retrieval_index_build",
    ReqMethod.SKILLS_RETRIEVAL_INDEX_CANCEL: "handle_skills_retrieval_index_cancel",
    ReqMethod.SKILLS_RETRIEVAL_SEARCH: "handle_skills_retrieval_search",
    ReqMethod.SKILLS_RETRIEVAL_TREE: "handle_skills_retrieval_tree",
    ReqMethod.SKILLS_GRAPH_BUILD: "handle_skills_graph_build",
    ReqMethod.SKILLS_GRAPH_STATUS: "handle_skills_graph_status",
    ReqMethod.SKILLS_GRAPH_GET: "handle_skills_graph_get",
    ReqMethod.SKILLS_GRAPH_CANCEL: "handle_skills_graph_cancel",
    ReqMethod.SKILLS_EXPERIENCE_LIST: "handle_skills_experience_list",
    ReqMethod.SKILLS_EXPERIENCE_REQUEST: "handle_skills_experience_request",
    ReqMethod.SKILLS_EVOLUTION_STATUS: "handle_skills_evolution_status",
    ReqMethod.SKILLS_EVOLUTION_GET: "handle_skills_evolution_get",
    ReqMethod.SKILLS_EVOLUTION_SAVE: "handle_skills_evolution_save",
    ReqMethod.SKILLS_VISIBILITY_GET: "handle_skills_visibility_get",
    ReqMethod.SKILLS_VISIBILITY_SET: "handle_skills_visibility_set",
    ReqMethod.SKILLS_VISIBILITY_UPDATE: "handle_skills_visibility_update",
    # skills.sync.* 仅保留 reload：web 进程 HTTP apply 落盘后的进程间通知，
    # 不落盘、只触发重建。diff / package / apply 不进 WS 路由——它们的
    # token 鉴权只在 HTTP 层（/skill-sync/*），经 WS 调用会绕过鉴权；
    # 且 WS package 无人清理临时目录、WS apply 的 zip_bytes 无法过 JSON
    # 序列化，均不可用。外部统一走 HTTP，进程内测试直调 SkillManager。
    ReqMethod.SKILL_SYNC_RELOAD: "handle_skill_sync_reload",
}

_SESSION_ASSET_ROUTES: dict[ReqMethod, str] = {
    ReqMethod.SESSION_ASSETS_LIST: "handle_session_assets_list",
    ReqMethod.SESSION_ASSETS_REGISTER: "handle_session_assets_register",
    ReqMethod.SESSION_ASSETS_RENAME: "handle_session_assets_rename",
    ReqMethod.SESSION_ASSETS_REMOVE: "handle_session_assets_remove",
}

# Handlers that persist a Skill visibility document; every one of them must
# trigger a rail refresh so a grant or a revocation takes effect on the next
# turn. The read-only ``get`` deliberately stays out.
_SKILL_VISIBILITY_WRITE_HANDLERS: frozenset[str] = frozenset(
    {
        "handle_skills_visibility_set",
        "handle_skills_visibility_update",
    }
)

# 同步 handler 涉及技能目录与 local_skills，处理前须重载磁盘 state，
# 保证 AgentServer 长生命周期 _skill_manager 实例看到最新状态
# （handle_skill_sync_reload：web 进程刚落盘，state 必须重读）。
_SKILL_SYNC_HANDLERS: frozenset[str] = frozenset(
    {
        "handle_skill_sync_reload",
    }
)

# 已收缩出 WS 路由的同步方法：合法枚举值不会被入口解析拦截，须在
# _handle_skills_request 显式拒绝，否则落入聊天路径触发空 query 的
# LLM 调用。
_SKILL_SYNC_WS_REJECTED: frozenset[ReqMethod] = frozenset(
    {
        ReqMethod.SKILL_SYNC_DIFF,
        ReqMethod.SKILL_SYNC_PACKAGE,
        ReqMethod.SKILL_SYNC_APPLY,
    }
)

_PLUGIN_ROUTES: dict[ReqMethod, str] = {
    ReqMethod.PLUGINS_LIST: "handle_plugins_list",
    ReqMethod.PLUGINS_INSTALL: "handle_plugins_install",
    ReqMethod.PLUGINS_UNINSTALL: "handle_plugins_uninstall",
    ReqMethod.PLUGINS_ENABLE: "handle_plugins_enable",
    ReqMethod.PLUGINS_DISABLE: "handle_plugins_disable",
    ReqMethod.PLUGINS_RELOAD: "handle_plugins_reload",
}

# Catalog + lifecycle: method → package_manager callable.
_PACKAGE_ROUTES: dict[ReqMethod, str] = {
    ReqMethod.AGENT_GROUPS_LIST: "list_agent_groups",
    ReqMethod.AGENT_GROUPS_SHOW: "show_agent_group",
    ReqMethod.AGENT_GROUPS_FILE_LIST: "list_agent_group_files",
    ReqMethod.AGENT_GROUPS_FILE_READ: "read_agent_group_file",
    ReqMethod.AGENT_GROUPS_CREATE: "create_agent_group",
    ReqMethod.AGENT_GROUPS_IMPORT_LOCAL: "import_agent_group",
    ReqMethod.AGENT_GROUPS_INSTALL: "install_agent_group",
    ReqMethod.AGENT_GROUPS_UNINSTALL: "uninstall_agent_group",
    ReqMethod.AGENT_TEMPLATES_LIST: "list_agent_templates",
    ReqMethod.AGENT_TEMPLATES_SHOW: "show_agent_template",
    ReqMethod.AGENT_TEMPLATES_FILE_LIST: "list_agent_template_files",
    ReqMethod.AGENT_TEMPLATES_FILE_READ: "read_agent_template_file",
    ReqMethod.AGENT_TEMPLATES_CREATE: "create_agent_template",
    ReqMethod.AGENT_TEMPLATES_UPDATE: "update_agent_template",
    ReqMethod.AGENT_TEMPLATES_DELETE: "delete_agent_template",
    ReqMethod.AGENT_TEMPLATES_IMPORT_LOCAL: "import_agent_template",
    ReqMethod.AGENT_TEMPLATES_INSTALL: "install_agent_template",
    ReqMethod.AGENT_TEMPLATES_UNINSTALL: "uninstall_agent_template",
    ReqMethod.PLUGIN_PACKAGES_LIST: "list_plugin_packages",
    ReqMethod.PLUGIN_PACKAGES_SHOW: "show_plugin_package",
    ReqMethod.PLUGIN_PACKAGES_CREATE: "create_plugin_package",
    ReqMethod.PLUGIN_PACKAGES_IMPORT_LOCAL: "import_plugin_package",
    ReqMethod.PLUGIN_PACKAGES_INSTALL: "install_plugin_package",
    ReqMethod.PLUGIN_PACKAGES_UNINSTALL: "uninstall_plugin_package",
}

_AGENT_GROUP_PACKAGE_METHODS: frozenset[ReqMethod] = frozenset(
    {
        ReqMethod.AGENT_GROUPS_LIST,
        ReqMethod.AGENT_GROUPS_SHOW,
        ReqMethod.AGENT_GROUPS_FILE_LIST,
        ReqMethod.AGENT_GROUPS_FILE_READ,
        ReqMethod.AGENT_GROUPS_CREATE,
        ReqMethod.AGENT_GROUPS_IMPORT_LOCAL,
        ReqMethod.AGENT_GROUPS_INSTALL,
        ReqMethod.AGENT_GROUPS_UNINSTALL,
    }
)

_SKILL_COMMAND_REGEX = re.compile(
    r"^/skills use\s+(?P<skill_names>[^,]+)\s*,\s*(?P<query>.*)$"
)

# /statusline prompt-type 模式：
# 用户输入 "/statusline <描述>" → 让父代理调用内置 statusline-setup 子代理
# 排除已知子命令（set, padding, clear, help, json）——这些由 TUI 前端本地处理，
# 但如果消息经过 Gateway 传到 AgentServer，后端也需要区分。
_STATUSLINE_KNOWN_SUBCOMMANDS = {"set", "padding", "clear", "help", "json", "get"}
_STATUSLINE_PROMPT_REGEX = re.compile(
    r"^/statusline\s+(?P<description>.+)$"
)

# Backward-compatible alias for tests and callers that imported the old name.
# The text is now the dedicated subagent's system prompt, not a suffix appended
# to every parent-agent user turn.
_STATUSLINE_SETUP_PROMPT = STATUSLINE_SETUP_SYSTEM_PROMPT

# Private marker used by the async canonical builder before prompt.context has
# completed. It must never cross the adapter boundary.
_DEFERRED_PROMPT = object()


def _handle_skills_use_slash_command(query: str) -> Tuple[list, str]:
    """Handle the /skills use slash command"""
    stripped = query.strip()
    if not stripped.startswith("/skills use"):
        return [], query

    skill_list = []
    matches = _SKILL_COMMAND_REGEX.match(stripped)
    if matches:
        skill_list.append(matches.group("skill_names")) # Currently only extracts one skill
        new_query = matches.group("query")
        return skill_list, new_query
    else:
        logger.warning(f"Couldn't parse command: {stripped}")
        return [], query


def _handle_statusline_prompt_command(query: str) -> Tuple[str, str]:
    """处理 /statusline <prompt>

    不调用 /skills 命令。返回一条让父代理通过 ``task_tool`` 调用内置
    ``statusline-setup`` 子代理的调度指令。

    Args:
        query: 用户原始输入（含 "/statusline" 前缀）

    Returns:
        (dispatch_prompt, description) — 子代理调度指令和提取的描述
        如果不是 /statusline prompt 模式，返回 ("", query)
    """
    stripped = query.strip()
    if not stripped.startswith("/statusline"):
        return "", query

    match = _STATUSLINE_PROMPT_REGEX.match(stripped)
    if match:
        description = match.group("description").strip()
        # 排除已知子命令——它们由 TUI 前端本地处理，不应被当作 prompt
        first_word = description.split()[0] if description else ""
        if first_word in _STATUSLINE_KNOWN_SUBCOMMANDS:
            return "", query
        if description:
            # 把用户的描述转化为让 Agent 自动配置状态栏的 prompt
            return build_statusline_setup_dispatch(description), description

    # /statusline 无参数 → 不是 prompt 模式（TUI 应已拦截处理 help）
    return "", query


def build_user_prompt(content: str | dict, files: dict, channel: str, language: str, *,
    trusted_dirs: list[str] | None = None, metadata: dict[str, Any] | None = None,
    skills: list[str] | None = None,
    origin_kind: str = HOST_USER_ORIGIN_INTERNAL) -> str:
    """Build the user prompt for an agent.

    Thin wrapper over :meth:`UserTurn.render` — the single renderer shared by
    single-agent and team runs. Kept for callers that hold loose arguments
    rather than a ``UserTurn``.

    Args:
        content: The user's message text, or an A2UI client-event dict.
        files: ``chat.send`` files mapping carrying uploaded attachments.
        channel: Originating channel id.
        language: Preferred response language.
        trusted_dirs: Directories the client declared as trusted.
        metadata: Request metadata (sender / chat_type / interaction context).
        skills: 显式传入的 skill 名列表（来自 params.skills，前端从 content 提取）。
            若提供，直接作为 skills_to_use，且 **不再对 content 做 /skills use 剥离**
            （content 原样保留，如 "帮我用 /doc写文档"）。
            若为 None，回退到从 content 文本解析 /skills use（兼容 IM/CLI 老路径），
            同样不剥离 content，仅提取 skill 名。

    Returns:
        The rendered prompt.
    """
    return UserTurn(
        text=content,
        channel=channel,
        language=language,
        files=files or {},
        trusted_dirs=trusted_dirs,
        skills=skills,
        metadata=metadata,
        origin_kind=origin_kind,
    ).render()


class JiuWenSwarm:
    """JiuWenSwarm 统一门面.

    提供：
    - SDK 工厂路由
    - 统一对外 API（create_instance, reload_agent_config, process_message, process_message_stream）
    - 公共编排（session 队列、Skills 路由、heartbeat、流式包装）
    """

    # Keep a small bounded hand-off buffer between the agent producer and the
    # WebSocket consumer.  An unbounded queue lets a fast Team runtime retain
    # every pending AgentResponseChunk while a slow client is sending earlier
    # chunks, which raises the process RSS across short-lived TUI sessions.
    STREAM_QUEUE_MAXSIZE = 64

    async def configure_process_cli_run(
        self, *, max_turns: int | None, host_tools: tuple[Any, ...]
    ) -> None:
        """Apply a transient machine invocation to the ready single-Agent adapter."""
        adapter = self._ensure_adapter()
        configure = getattr(adapter, "configure_process_cli_run", None)
        if not callable(configure):
            raise ValueError("process CLI run options require a single-Agent adapter")
        await configure(max_turns=max_turns, host_tools=host_tools)

    def __init__(self, *, _defer_skill_manager: bool = False) -> None:
        self._defer_skill_manager = _defer_skill_manager
        self._skill_manager_init_lock = _threading.Lock()
        self._skill_manager_instance: Any = None
        if not _defer_skill_manager:
            self._prepare_skill_library()
        self._adapter: AgentAdapter | None = None
        # PersonalContext Rail follows the Host runtime switch.  Keep the
        # latest snapshot on the facade so a lazily-created adapter inherits
        # the current state before its first rail synchronization.
        self._personal_context_runtime_enabled: bool = False
        self._sdk_name: str | None = None
        if not _defer_skill_manager:
            self._skill_manager = _skill_symbol("SkillManager")(
                workspace_dir=str(get_agent_workspace_dir())
            )
        self._session_asset_manager = get_session_asset_manager()
        self._session_manager = SessionManager()
        self._heartbeat_service: Any | None = None
        self._permissions_changed_notifier: Callable[[], None] | None = None
        self._permissions_external_input_context_builder: Callable[..., Any] | None = None
        # Preserve an SDK-declared root Agent across the SkillNet rebuild hook.
        # Default Agent builds retain their historical no-argument reload path.
        self._runtime_agent_create_snapshot: tuple[
            dict[str, Any] | None,
            str,
            str | None,
            dict[str, Any] | None,
        ] | None = None
        # SkillDev 模式：懒初始化，首次 skilldev.* 请求时构造
        self._skilldev_service = None

    @property
    def _skill_manager(self) -> Any:
        return self._get_skill_manager()

    @_skill_manager.setter
    def _skill_manager(self, manager: Any) -> None:
        self._skill_manager_instance = manager

    def _get_skill_manager(self) -> Any:
        manager = getattr(self, "_skill_manager_instance", None)
        if manager is None:
            with self._skill_manager_init_lock:
                manager = self._skill_manager_instance
                if manager is None:
                    manager = _skill_symbol("SkillManager")(
                        workspace_dir=str(get_agent_workspace_dir())
                    )
                    manager.set_skillnet_install_complete_hook(self._on_skillnet_install_complete)
                    self._skill_manager_instance = manager
        return manager

    def set_heartbeat_service(self, service: Any | None) -> None:
        """Inject the AgentServer-owned Heartbeat runtime before adapter creation."""
        self._heartbeat_service = service
        # Team members are assembled declaratively outside the single-agent
        # adapter. Publish the same process-owned service to their build context;
        # this is dependency injection only, never scheduler ownership.
        from jiuwenswarm.agents.swarm.context import set_heartbeat_job_service

        set_heartbeat_job_service(service)
        if self._adapter is not None and hasattr(self._adapter, "set_heartbeat_service"):
            self._adapter.set_heartbeat_service(service)

    @staticmethod
    def _prepare_skill_library() -> None:
        """Pin the single Skill library and retire legacy per-workspace views.

        Runs before any adapter, team or rail is built so legacy view directories
        are gone by the time anything reads a team workspace. Correctness no
        longer depends on that ordering: the migration seeds its allow lists at
        ``AUTHORITY_MIGRATION``, which outranks the config seeds written during
        assembly whichever one lands first. The agent-teams home still has to be
        pinned before the scan, otherwise it would look under openJiuWen's own
        default root instead of this instance's workspace.

        Single-agent mode is untouched by all of this: it reads the same library
        directory it always did and owns no visibility document.
        """
        try:
            from jiuwenswarm.agents.harness.team.bootstrap import (
                configure_agent_teams_home,
            )

            configure_agent_teams_home()
            configure_skill_library()
            migrate_team_skill_views()
        except Exception as exc:
            logger.warning("[JiuWenSwarm] skill library preparation failed: %s", exc)

    def _get_skilldev_service(self):
        """懒初始化并返回 SkillDevService 实例.

        SkillDevService 是无状态的，单实例即可服务所有请求。
        首次调用时从当前 JiuWenSwarm 配置中提取最小依赖并构造。
        """
        if self._skilldev_service is not None:
            return self._skilldev_service

        from jiuwenswarm.agents.harness.common.tools.mcp_toolkits import get_mcp_tools
        from jiuwenswarm.common.utils import get_workspace_dir
        from jiuwenswarm.server.runtime.skill.skilldev import (
            SkillDevDeps,
            SkillDevService,
            StateStore,
            WorkspaceProvider,
        )

        skilldev_base = get_workspace_dir() / "skilldev"
        state_store = StateStore(skilldev_base)
        workspace_provider = WorkspaceProvider(skilldev_base)

        config = get_config()
        model_configs = config.get("models", {})
        default_model = model_configs.get("default", {})

        deps = SkillDevDeps(
            model_name=default_model.get("model_name", ""),
            model_client_config=default_model.get("model_client_config", {}),
            mcp_tools_factory=get_mcp_tools,  # 直接复用已加载的 MCP 工具工厂
            sysop_config=None,
            state_store=state_store,
            workspace_provider=workspace_provider,
        )
        self._skilldev_service = SkillDevService(deps)
        logger.info("[JiuWenSwarm] SkillDevService 初始化完成")
        return self._skilldev_service

    def _ensure_adapter(self, *, mode: str = "agent") -> AgentAdapter:
        """确保 adapter 已初始化，如果未初始化则根据环境变量和 mode 创建."""
        if self._adapter is None:
            self._sdk_name = resolve_sdk_choice()
            self._adapter = create_adapter(self._sdk_name, mode=mode)
            skill_factory = getattr(self._adapter, "set_skill_manager_factory", None)
            if mode == "minimal" and self._defer_skill_manager and callable(skill_factory):
                skill_factory(self._get_skill_manager)
            elif hasattr(self._adapter, "set_skill_manager"):
                self._adapter.set_skill_manager(self._skill_manager)
            if hasattr(self._adapter, "set_heartbeat_service"):
                self._adapter.set_heartbeat_service(self._heartbeat_service)
            setter = getattr(
                self._adapter, "set_personal_context_runtime_enabled", None
            )
            if callable(setter):
                setter(self._personal_context_runtime_enabled)
            if hasattr(self._adapter, "set_permissions_changed_notifier"):
                self._adapter.set_permissions_changed_notifier(
                    self._permissions_changed_notifier
                )
            if hasattr(self._adapter, "set_permissions_external_input_context_builder"):
                self._adapter.set_permissions_external_input_context_builder(
                    self._permissions_external_input_context_builder
                )
            manager = self._skill_manager_instance
            if manager is not None:
                manager.set_skillnet_install_complete_hook(self._on_skillnet_install_complete)
            logger.info("[JiuWenSwarm] Initialized adapter: sdk=%s, mode=%s", self._sdk_name, mode)
        return self._adapter

    def set_personal_context_runtime_enabled(self, enabled: bool) -> None:
        """Store and forward the PersonalContext Host runtime switch."""

        self._personal_context_runtime_enabled = bool(enabled)
        adapter = self._adapter
        setter = (
            getattr(adapter, "set_personal_context_runtime_enabled", None)
            if adapter is not None
            else None
        )
        if callable(setter):
            setter(self._personal_context_runtime_enabled)

    async def refresh_personal_context_rail(self) -> None:
        """Refresh the PersonalContext Rail without creating an Agent."""

        adapter = self._adapter
        refresher = (
            getattr(adapter, "refresh_personal_context_rail", None)
            if adapter is not None
            else None
        )
        if callable(refresher):
            await refresher()

    def set_permissions_changed_notifier(
        self,
        notifier: Callable[[], None] | None,
    ) -> None:
        """Inject the host composition callback for persisted permission changes."""
        self._permissions_changed_notifier = notifier
        if self._adapter is not None and hasattr(
            self._adapter, "set_permissions_changed_notifier"
        ):
            self._adapter.set_permissions_changed_notifier(notifier)

    def set_permissions_external_input_context_builder(
        self,
        builder: Callable[..., Any] | None,
    ) -> None:
        """Inject the Host external-input permission publication context."""
        self._permissions_external_input_context_builder = builder
        if self._adapter is not None and hasattr(
            self._adapter, "set_permissions_external_input_context_builder"
        ):
            self._adapter.set_permissions_external_input_context_builder(builder)

    @staticmethod
    def _adapter_mode_for_request(request: AgentRequest) -> str:
        """选择 Deep / Code adapter。

        Web 请求（显式携带 ``work_mode``）由 ``work_mode`` 决定 profile：
        ``code`` 走 CodeAdapter，``work`` 走 DeepAdapter。TUI 等历史客户端不带
        ``work_mode``，继续按完整 mode 串判定，行为不变。
        """
        params = request.params if isinstance(request.params, dict) else {}
        work_mode = read_request_work_mode(params)
        raw_mode = params.get("mode", "")
        mode = canonicalize_mode_text(raw_mode)
        if is_normal_mode(mode):
            return NORMAL_MODE
        if work_mode is not None and is_web_composable_mode(mode or "agent"):
            return "code" if work_mode == "code" else "agent"
        if is_code_profile_mode(mode) or mode == "code":
            return "code"
        return "agent"

    async def create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "agent",
        sub_mode: str = None,
        agent_definition: dict[str, Any] | None = None,
    ) -> None:
        """初始化 Agent 实例.

        Args:
            config: 可选配置，透传给底层 adapter.
            mode: 实例化模式，"claw"（默认）或 "code"，透传给底层 adapter.
            sub_mode: 子模式
        """
        runtime_agent_snapshot = (
            (
                deepcopy(config) if config is not None else None,
                mode,
                sub_mode,
                deepcopy(agent_definition),
            )
            if agent_definition is not None or is_normal_mode(mode)
            else None
        )
        adapter = self._ensure_adapter(mode=mode)
        create_kwargs: dict[str, Any] = {"mode": mode, "sub_mode": sub_mode}
        if agent_definition is not None:
            create_kwargs["agent_definition"] = dict(agent_definition)
        await adapter.create_instance(config, **create_kwargs)
        self._runtime_agent_create_snapshot = runtime_agent_snapshot
        logger.info(
            "[JiuWenSwarm] Agent instance created: sdk=%s, mode=%s, sub_mode=%s",
            self._sdk_name, mode, sub_mode,
        )

        sm = self._session_manager
        if hasattr(adapter, "try_start_dreaming"):
            asyncio.create_task(adapter.try_start_dreaming(
                busy_checker=lambda: sm.has_active_tasks(),))

    async def _on_skillnet_install_complete(self) -> None:
        """Reload the agent and refresh live team skill rails after async install."""
        snapshot = self._runtime_agent_create_snapshot
        if snapshot is None:
            await self.create_instance()
        else:
            config, mode, sub_mode, definition = deepcopy(snapshot)
            await self.create_instance(
                config,
                mode=mode,
                sub_mode=sub_mode,
                agent_definition=definition,
            )
        await self._reload_team_skill_rails()

    @staticmethod
    async def _reload_team_skill_rails(session_id: str | None = None) -> None:
        """Re-scan the shared Skill library for live team members.

        Replaces the old shared-link refresh: teams no longer own a mirrored
        ``skills/`` directory, so nothing has to be re-linked. What still needs
        a nudge is each running member's in-memory Skill rail, which otherwise
        keeps serving the library listing from before the change.

        Args:
            session_id: Restrict the reload to one session; None reloads all.
        """
        try:
            from jiuwenswarm.agents.harness.team import (
                reload_team_skill_views_across_managers,
            )

            await reload_team_skill_views_across_managers(session_id)
        except Exception as exc:
            logger.warning("[JiuWenSwarm] team skill view reload failed: %s", exc)

    async def _refresh_skill_rails_after_change(self) -> None:
        """轻量刷新 skill rail，避免 uninstall 后全量重建 agent 实例.

        SkillUseRail 通过 reload_skills() 重新扫描 skills_dir 并清除已删除的 skill 缓存，
        无需重建整个 agent（省去 _get_tool_cards + _build_agent_rails + create_deep_agent 开销）。
        """
        adapter = self._adapter
        if adapter is None:
            return
        if hasattr(adapter, "refresh_skill_rails"):
            await adapter.refresh_skill_rails()

    async def reload_agent_config(
            self,
            config_base: dict[str, Any] | None = None,
            env_overrides: dict[str, Any] | None = None,
            target_session_id: str | None = None,
            reload_scopes: set[str] | None = None,
    ) -> None:
        """从配置重新加载.

        Args:
            config_base: 可选的完整配置快照；传入时优先使用它而不是读取本地 config.yaml。
            env_overrides: 可选的环境变量增量；仅覆盖请求中出现的 key。
            target_session_id: 可选的目标 session id；传入时限制 session adapter 级联热更新范围。
            reload_scopes: 可选的精确配置作用域，用于定向热更新。
        """
        adapter = self._ensure_adapter()
        if hasattr(adapter, "try_stop_dreaming"):
            await adapter.try_stop_dreaming()
        await adapter.reload_agent_config(
            config_base,
            env_overrides,
            target_session_id=target_session_id,
            reload_scopes=reload_scopes,
        )
        logger.info("[JiuWenSwarm] Agent config reloaded: sdk=%s", self._sdk_name)
        if hasattr(adapter, "try_start_dreaming"):
            sm = self._session_manager
            asyncio.create_task(adapter.try_start_dreaming(
                busy_checker=lambda: sm.has_active_tasks(),))

    def has_smart_permission_lifecycle(self, config: dict[str, Any]) -> bool:
        checker = getattr(self._adapter, "has_smart_permission_lifecycle", None)
        return bool(callable(checker) and checker(config))

    async def reload_permissions_config(self, config: dict[str, Any], *, include_legacy: bool) -> None:
        if self.has_smart_permission_lifecycle(config):
            await self._adapter.notify_permissions_changed(config, include_legacy=include_legacy)
        elif include_legacy:
            await self.reload_agent_config(config_base=config, env_overrides={})

    async def prepare_kernel(self, *, mode: str) -> None:
        adapter = self._ensure_adapter(mode="code" if mode.startswith("code") else "agent")
        prepare = getattr(adapter, "prepare_kernel", None)
        if callable(prepare):
            await prepare()

    async def prepare_session(
        self,
        *,
        session_id: str,
        channel_id: str,
        mode: str,
        project_dir: str | None = None,
        speculative_prewarm: bool = False,
    ) -> None:
        """Initialize and start the session-owned DeepAgent without sending input."""
        adapter_mode = NORMAL_MODE if is_normal_mode(mode) else "code" if mode.startswith("code") else "agent"
        adapter = self._ensure_adapter(mode=adapter_mode)
        prepare = getattr(adapter, "prepare_session", None)
        if not callable(prepare):
            raise RuntimeError("active adapter does not support session prewarming")
        await prepare(
            session_id=session_id,
            channel_id=channel_id,
            mode=mode,
            project_dir=project_dir,
            **({"speculative_prewarm": True} if speculative_prewarm else {}),
        )

    def build_inputs(self, request: AgentRequest) -> Tuple[dict[str, Any], str, UserTurn]:
        """Build inputs for legacy synchronous callers.

        Production AgentServer paths use :meth:`build_inputs_async` so the
        prompt.context event completes before the user turn is rendered.
        """
        return self._build_inputs(request)

    async def build_inputs_async(
        self,
        request: AgentRequest,
    ) -> Tuple[dict[str, Any], str, UserTurn]:
        """Build inputs through the event-aware asynchronous canonical path."""
        return await self._build_inputs_async(request)

    async def _build_inputs_async(
        self,
        request: AgentRequest,
    ) -> Tuple[dict[str, Any], str, UserTurn]:
        """Build inputs after preparing the turn's prompt.context collection."""
        try:
            inputs, memory_mode, turn = self._build_inputs(request, render_prompt=False)
        except TypeError as exc:
            # Keep test doubles and downstream subclasses that still expose the
            # pre-event one-argument override working; they already return a
            # rendered query and cannot participate in deferred preparation.
            if "render_prompt" not in str(exc):
                raise
            inputs, memory_mode, turn = self._build_inputs(request)
        if inputs.get("query") is _DEFERRED_PROMPT:
            raw_cwd = inputs.get("cwd")
            cwd = raw_cwd if isinstance(raw_cwd, str) else None
            turn = await prepare_prompt_context(turn, request, cwd=cwd)
            inputs["query"] = turn.render()
            if isinstance(turn.text, str) and "/statusline" in turn.text:
                logger.info(
                    "[_build_inputs][STATUSLINE] 原始 query=%s, 最终 prompt 长度=%d, "
                    "包含 statusline-setup 调度=%s",
                    turn.text[:200],
                    len(inputs["query"]) if isinstance(inputs["query"], str) else 0,
                    "statusline-setup" in inputs["query"]
                    if isinstance(inputs["query"], str)
                    else False,
                )
        return inputs, memory_mode, turn

    def _build_inputs(
        self,
        request: AgentRequest,
        *,
        render_prompt: bool = True,
    ) -> Tuple[dict[str, Any], str, UserTurn]:
        """构建 adapter 所需的 inputs 字典.

        Returns:
            ``(inputs, memory_mode, turn)`` — ``turn`` is the rendered user turn;
            ``turn.text`` keeps the user's own words for callers that parse them.
        """
        from openjiuwen.core.session.interaction.interactive_input import (
            InteractiveInput,
        )

        from jiuwenswarm.common.schema.chat_send import ChatSendParams

        params: ChatSendParams = request.params if isinstance(request.params, dict) else {}
        normal_mode = is_normal_mode(params.get("mode"))
        normal_eval = normal_mode and is_eval_mode()
        config_base = None if normal_eval else get_config()
        memory_mode = "off" if normal_eval else get_memory_mode(config_base)
        query = params.get("query")
        if query is None or query == "":
            query = params.get("content", "")
        if (query is None or query == "") and isinstance(params, dict):
            message = params.get("message")
            if isinstance(message, str):
                query = message
            elif message is not None:
                query = message
        from jiuwenswarm.runtime.app_role import app_role_instructions, validate_app_role_request
        from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

        session_metadata = (
            get_session_metadata(request.session_id, enable_writeback=False) if request.session_id else {}
        )
        if app_role_instructions(session_metadata) is not None:
            validate_app_role_request(session_metadata, params)
            turn = UserTurn(text=query, channel=request.channel_id or "web", language="zh", files={})
            return {
                "conversation_id": request.session_id, "query": query,
                "enable_memory": False, "supports_user_interaction": False,
            }, "off", turn
        # /debug 请求级指令：仅 agent/code 在此剥离前缀；team 自行从
        # ``turn.text`` 解析 /debug（见 team_helpers），故此处对 team 不剥离。
        _request_debug = False
        _dbg_mode = params.get("mode")
        _dbg_mode_s = _dbg_mode.strip().lower() if isinstance(_dbg_mode, str) else ""
        cross_session_turn = isinstance(
            params.get(SESSION_MESSAGE_INTERNAL_KEY), dict
        )
        team_turn = params.get("team") or is_team_runtime_mode(_dbg_mode_s)
        if not cross_session_turn and not team_turn:
            if isinstance(query, str):
                from jiuwenswarm.server.runtime.debug_trace.directives import (
                    strip_debug_directive,
                )
                query, _request_debug = strip_debug_directive(query)
        if self._is_malformed_team_plan_approval_payload(params):
            raise _TeamPlanApprovalPayloadError(self._team_plan_approval_payload_error_message())
        request_channel = str(request.channel_id or "").strip()
        channel = request_channel or (
            request.session_id.split('_')[0] if request.session_id else "web"
        )
        from jiuwenswarm.common.i18n import try_normalize_preferred_language
        from jiuwenswarm.enterprise.config.preferred_language import (
            resolve_preferred_language,
        )

        # Per-request UI language overrides memo / yaml preferred_language.
        ui_language = try_normalize_preferred_language(params.get("ui_language"))
        language = ui_language if ui_language is not None else resolve_preferred_language(
            config=config_base, use_request_memo=normal_eval,
        )

        # Get trusted directories from request params (passed by TUI)
        trusted_dirs: list[str] = []
        raw_trusted_dirs = params.get("trusted_dirs")
        if isinstance(raw_trusted_dirs, list):
            for d in raw_trusted_dirs:
                if isinstance(d, str) and d.strip():
                    trusted_dirs.append(d.strip())
        # 用户选中的 skill 名列表（前端从 content 提取，如 /doc /review）。
        # 若提供，build_user_prompt 直接用作 skills_to_use、且不剥离 content。
        skills: list[str] | None = None
        raw_skills = params.get("skills")
        if isinstance(raw_skills, list):
            skills = [s.strip() for s in raw_skills if isinstance(s, str) and s.strip()] or None
        metadata = dict(request.metadata or {}) if isinstance(request.metadata, dict) else {}
        # params.metadata.scene / target_skill 并入 prompt 上下文
        param_metadata = params.get("metadata") if isinstance(params, dict) else None
        if isinstance(param_metadata, dict):
            metadata = {**metadata, **param_metadata}
        metadata.pop(TEAM_EXECUTION_CONTEXT_METADATA_KEY, None)
        starter_context = _starter_interaction_context(params, query)
        if starter_context:
            _value_items = (
                str(metadata.get("interaction_context") or ""), starter_context
            )
            metadata["interaction_context"] = "\n\n".join(
                value for value in _value_items if value
            )
        origin_kind = (
            HOST_USER_ORIGIN_EXTERNAL
            if is_external_user_authored_dispatch(
                params,
                channel_id=channel,
                request_method=request.req_method,
                metadata=request.metadata,
            )
            else HOST_USER_ORIGIN_INTERNAL
        )
        param_project_dir = params.get("project_dir")
        metadata_project_dir = metadata.get("project_dir") if isinstance(metadata, dict) else None
        project_dir = (
            param_project_dir.strip()
            if isinstance(param_project_dir, str) and param_project_dir.strip()
            else metadata_project_dir.strip()
            if isinstance(metadata_project_dir, str) and metadata_project_dir.strip()
            else None
        )
        param_cwd = params.get("cwd")
        metadata_cwd = metadata.get("cwd") if isinstance(metadata, dict) else None
        cwd = (
            param_cwd.strip()
            if isinstance(param_cwd, str) and param_cwd.strip()
            else metadata_cwd.strip()
            if isinstance(metadata_cwd, str) and metadata_cwd.strip()
            else None
        )
        if request.metadata and request.metadata.get("interaction_context"):
            logger.info(
                "[_build_inputs][DEBUG] request.params.query=\n%s",
                query[:2000] if isinstance(query, str) else str(query)[:2000],
            )

        # One turn, one renderer: single-agent and team both deliver
        # ``turn.render()``. The team path additionally keeps ``turn.text`` to
        # parse directives / ``$member`` routing before it renders.
        files = params.get("files") or {}
        if request_channel == "web" and not cross_session_turn and isinstance(files, dict):
            from jiuwenswarm.server.runtime.attachments.video_attachments import video_upload_prompt_files

            files = video_upload_prompt_files(files, request.session_id)
        turn = UserTurn(
            text=query,
            channel=channel,
            language=language,
            files=files,
            trusted_dirs=trusted_dirs,
            skills=skills,
            metadata=metadata,
            origin_kind=origin_kind,
        )

        if isinstance(query, InteractiveInput):
            final_query = query
        else:
            answers = params.get("answers", [])
            if answers:
                request_id = params.get("request_id", "")
                source = params.get("source", "")
                interactive_input = self._build_interactive_input_from_answers(
                    request_id,
                    answers,
                    source,
                    interrupt_id=str(params.get("interrupt_id") or ""),
                )
                if interactive_input is not None:
                    final_query = interactive_input
                    turn = turn.with_text(interactive_input)
                elif render_prompt:
                    final_query = turn.render()
                else:
                    final_query = _DEFERRED_PROMPT
            else:
                if render_prompt:
                    final_query = turn.render()
                    # 调试日志：确认 /statusline 是否已改写为内置子代理调度
                    if isinstance(query, str) and "/statusline" in query:
                        logger.info(
                            "[_build_inputs][STATUSLINE] 原始 query=%s, 最终 prompt 长度=%d, "
                            "包含 statusline-setup 调度=%s",
                            query[:200],
                            len(final_query) if isinstance(final_query, str) else 0,
                            "statusline-setup" in final_query if isinstance(final_query, str) else False,
                        )
                else:
                    final_query = _DEFERRED_PROMPT

        inputs: dict[str, Any] = {
            "conversation_id": request.session_id,
            "query": final_query,
            "channel": channel,
            "language": language,
            # Only an explicit false disables interactive tools. Existing
            # clients that omit this capability remain backward compatible.
            "supports_user_interaction": params.get("supports_user_interaction") is not False,
        }
        if _request_debug:
            inputs["_request_debug"] = True
        skip_a2ui = bool(
            request.metadata and request.metadata.get("skip_a2ui") is True
        )
        if is_eval_mode() and isinstance(query, str) and not team_turn:
            # Unattended text turns do not consume interactive UI prompts.
            skip_a2ui = True
        if skip_a2ui:
            inputs["skip_a2ui"] = True

        # 传递 enable_memory 参数
        enable_memory = request.metadata.get("enable_memory", True) if request.metadata else True
        inputs["enable_memory"] = enable_memory

        # 传递 trusted_dirs 参数（用于 RuntimePromptRail 添加路径限制策略）
        if trusted_dirs:
            inputs["trusted_dirs"] = trusted_dirs
        if project_dir:
            inputs["project_dir"] = project_dir
        if cwd:
            inputs["cwd"] = cwd

        run = params.get("run")
        if run:
            inputs["run"] = run

        # 处理 cron 字段：将 params.cron 转换为 run 结构
        # scheduler 使用 params.cron 标识定时任务，需要转换为 run.kind="cron"
        # cron 信息放到 RunContext.extra 中
        cron = params.get("cron")
        if cron:
            inputs["run"] = {
                "kind": "cron",
                "context": {"extra": {"cron": cron}},
            }

        # DeepAgent normalizes inputs to a fixed InvokeInputs schema, so loose
        # top-level fields such as ``channel`` do not reach model-call rails.
        # RunContext.extra is the SDK-supported request-scoped extension point
        # and survives every ReAct iteration independently of the Agent mode.
        inputs["run"] = _with_request_runtime_context(
            inputs.get("run"),
            channel=request_channel,
            skip_a2ui=skip_a2ui,
        )
        # Only Host-authenticated provenance may select Agent/tool input. Never
        # trust a client-supplied copy inside the SDK's extensible run context.
        run_extra = inputs["run"]["context"]["extra"]
        # Explicit selectors belong to this turn, not history or a reused run
        # context. Keep the prompt and routing on the same parsing rules, and
        # clear stale nested selections even when this turn selects nothing.
        run_extra["skills"] = turn.resolved_skills
        run_extra.pop(SESSION_MESSAGE_INTERNAL_KEY, None)
        cross_session = metadata.get(SESSION_MESSAGE_INTERNAL_KEY)
        if isinstance(cross_session, dict):
            run_extra[SESSION_MESSAGE_INTERNAL_KEY] = dict(cross_session)

        # Per-request workspace_dir scopes one prompt's cwd to the given
        # directory; threaded into inputs["cwd"] which downstream init_cwd
        # installs onto openjiuwen's CwdState ContextVar. See E2A-protocol.md
        # section 11.6 for the wire contract and precedence rules.
        workspace_dir = params.get("workspace_dir")
        if isinstance(workspace_dir, str) and workspace_dir.strip():
            expanded = Path(workspace_dir).expanduser().resolve()
            try:
                expanded.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning(
                    "[JiuWenSwarm] workspace_dir %s mkdir failed (%s); "
                    "request falls back to params.cwd or the global default",
                    workspace_dir, exc,
                )
            else:
                # Scope BOTH cwd and workspace so the agent's tools (which
                # read get_cwd() for relative-path resolution) AND its
                # fs_operation sandbox (which gates absolute-path writes by
                # workspace membership) agree on the per-request root.
                inputs["cwd"] = str(expanded)
                inputs["workspace_dir"] = str(expanded)

        # The turn carries both the user's own words (``turn.text``, needed by
        # the team path for directive / ``$member`` / slash parsing) and the
        # single renderer that produced ``inputs["query"]``.
        if normal_mode:
            inputs["query"] = turn.text
            inputs["enable_memory"] = False
            inputs[TEAM_USER_TURN_KEY] = turn
            memory_mode = "off"
        return inputs, memory_mode, turn

    def _make_retry_without_a2ui_call(
            self,
            *,
            adapter: AgentAdapter,
            request: AgentRequest,
    ):
        async def retry_without_a2ui_call(query: str) -> str | None:
            if getattr(adapter, "_instance", None) is None:
                return None
            try:
                modified_request = AgentRequest(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    session_id=request.session_id,
                    chat_id=request.chat_id,
                    req_method=request.req_method,
                    params={**request.params, "query": query},
                    is_stream=False,
                    timestamp=request.timestamp,
                    metadata={**(request.metadata or {}), "skip_a2ui": True},
                )
                retry_inputs, _, _ = await self._build_inputs_async(modified_request)
                retry_inputs["_invoke_turn_id"] = request.request_id
                result = await adapter.process_message_impl(modified_request, retry_inputs)
                if result.ok and result.payload.get("content"):
                    return str(result.payload["content"])
            except Exception as exc:
                logger.warning(
                    "Retry without A2UI failed: request_id=%s error=%s",
                    request.request_id,
                    exc,
                )
            return None

        return retry_without_a2ui_call

    @staticmethod
    def _team_plan_approval_payload_error_message() -> str:
        return (
            "Malformed team.plan approval answer: expected structured "
            "`confirm_interrupt` payload with `plan_approval_kind`, "
            "`plan_content`, and `plan_language`."
        )

    @classmethod
    def _is_malformed_team_plan_approval_payload(cls, params: dict[str, Any]) -> bool:
        return (
            is_team_plan_mode(params.get("mode"))
            and str(params.get("source") or "").strip() == "confirm_interrupt"
            and isinstance(params.get("answers"), list)
            and bool(params.get("answers"))
            and "plan_approval_kind" in params
            and not cls._is_team_plan_confirm_answer(params)
        )

    def _make_retry_without_a2ui_call(
            self,
            *,
            adapter: AgentAdapter,
            request: AgentRequest,
    ):
        async def retry_without_a2ui_call(query: str) -> str | None:
            if getattr(adapter, "_instance", None) is None:
                return None
            try:
                modified_request = AgentRequest(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    session_id=request.session_id,
                    chat_id=request.chat_id,
                    req_method=request.req_method,
                    params={**request.params, "query": query},
                    is_stream=False,
                    timestamp=request.timestamp,
                    metadata={**(request.metadata or {}), "skip_a2ui": True},
                )
                retry_inputs, _, _ = await self._build_inputs_async(modified_request)
                retry_inputs["_invoke_turn_id"] = request.request_id
                result = await adapter.process_message_impl(modified_request, retry_inputs)
                if result.ok and result.payload.get("content"):
                    return str(result.payload["content"])
            except Exception as exc:
                logger.warning(
                    "Retry without A2UI failed: request_id=%s error=%s",
                    request.request_id,
                    exc,
                )
            return None

        return retry_without_a2ui_call

    @staticmethod
    def _build_interactive_input_from_answers(
            request_id: str,
            answers: list[dict],
            source: str = "",
            *,
            interrupt_id: str = "",
    ) -> Any:
        """从用户答案构建 InteractiveInput.

        Args:
            request_id: 工具调用 ID
            answers: 用户答案列表，每个答案对应一个问题
            source: 中断来源，用于区分 PermissionRail 和 AskUserRail
            interrupt_id: 所答中断的 id（chat.ask_user_question 事件携带）。
                没有时按工具调用 ID 回答：升级前挂起的中断、agent-core 分配
                id 之前流出的 ask_user 问题都没有 id，单独发布的旧版 IDE 插件
                也不会带

        Returns:
            InteractiveInput 实例
        """
        from openjiuwen.core.session.interaction.interactive_input import (
            InteractiveInput,
        )

        interactive_input = InteractiveInput()

        def address(value: Any) -> None:
            if interrupt_id:
                interactive_input.answer(interrupt_id, value)
            else:
                interactive_input.update(request_id, value)

        if source == CLIENT_TOOL_INTERRUPT_SOURCE:
            # One result per paused client tool call, by its interrupt id; a call left unanswered stays paused.
            for answer in client_tool_answers(answers):
                interactive_input.answer(answer.interrupt_id, answer.result)
            return interactive_input

        if source == "ask_user_interrupt":
            if not interrupt_id:
                from jiuwenswarm.agents.harness.common.rails.ask_user_contract import build_ask_user_interactive_input

                return build_ask_user_interactive_input(request_id, answers)
            answers_dict = {}
            free_text_answer: str | None = None
            for answer in answers:
                if isinstance(answer, dict):
                    question_text = str(answer.get("question", "") or "").strip()
                    selected_options = answer.get("selected_options", [])
                    custom_input = str(answer.get("custom_input", "") or "").strip()
                    if selected_options and isinstance(selected_options, list):
                        # Normalize each option to a stripped string, drop empties.
                        cleaned_options = [
                            str(raw_option or "").strip()
                            for raw_option in selected_options
                            if str(raw_option or "").strip()
                        ]
                        if custom_input:
                            # "Other" is only a UI placeholder. Preserve normal
                            # multi-select choices and append the user's text.
                            normal_options = [
                                option for option in cleaned_options if option != "Other"
                            ]
                            if normal_options:
                                answer_value: Any = [*normal_options, custom_input]
                            else:
                                answer_value = custom_input
                        elif len(cleaned_options) == 1:
                            # Bare "Other" without custom text is incomplete (#2330).
                            sole = cleaned_options[0]
                            answer_value = "" if sole == "Other" else sole
                        elif cleaned_options:
                            # Multi-select: preserve real choices; drop placeholder-only Other.
                            normal_options = [
                                option for option in cleaned_options if option != "Other"
                            ]
                            answer_value = normal_options if normal_options else ""
                        else:
                            answer_value = ""
                    elif custom_input:
                        answer_value = custom_input
                    else:
                        answer_value = ""
                    if question_text and answer_value:
                        answers_dict[question_text] = answer_value
                    elif answer_value:
                        free_text_answer = (
                            answer_value
                            if isinstance(answer_value, str)
                            else ", ".join(answer_value)
                        )
            if not answers_dict and free_text_answer:
                answers_dict["__free_text__"] = free_text_answer
            address({"answers": answers_dict})
            logger.info(
                "[JiuWenSwarm] AskUserRail InteractiveInput.update: request_id=%s "
                "answer_count=%s",
                request_id,
                len(answers_dict),
            )
            return interactive_input

        if source in EVOLUTION_INTERRUPT_METADATA_SOURCES:
            answer = answers[0] if answers else {}
            selected_options = answer.get("selected_options", []) if isinstance(answer, dict) else []
            custom_input = answer.get("custom_input", "") if isinstance(answer, dict) else ""
            value = str(selected_options[0] if selected_options else "").strip()
            action_by_value = {
                "accept": "allow_once",
                "接收": "allow_once",
                "接受": "allow_once",
                "allow_once": "allow_once",
                "本次允许": "allow_once",
                "Allow Once": "allow_once",
                "allow_always": "allow_always",
                "总是允许": "allow_always",
                "Always Allow": "allow_always",
                "reject": "reject",
                "拒绝": "reject",
                "Reject": "reject",
            }
            action = action_by_value.get(value)
            if action is None:
                _warn_unrecognised_approval_option(
                    "SkillEvolutionApproval", source, request_id, value, "rejected_as_unknown_option"
                )
                action = "reject"
            elif action == "allow_always" and is_enterprise():
                # 企业版不提供「总是允许」；旧前端或伪造请求仍回传时降级为本次允许。
                action = "allow_once"
            payload = {"action": action}
            if custom_input:
                payload["feedback"] = custom_input
            address(payload)
            logger.info(
                "[JiuWenSwarm] SkillEvolutionApproval InteractiveInput.update: request_id=%s payload=%s",
                request_id, payload
            )
            return interactive_input

        if source and source not in {
            "permission_interrupt",
            "confirm_interrupt",
        }:
            return None

        answer = answers[0] if answers else {}
        selected_options = answer.get("selected_options", []) if isinstance(answer, dict) else []
        custom_input = answer.get("custom_input", "") if isinstance(answer, dict) else ""

        value = selected_options[0] if selected_options else ""

        # 选项字符串来自各渲染端：web / CLI 回传 ``value``，TUI 回传 ``label``。
        # 统一走 ``permission_options`` 的词表解析，别在这里再维护一份字面量元组。
        action = resolve_permission_action(value)

        if action == ALLOW_ONCE:
            confirm_payload = {"approved": True, "auto_confirm": False, "feedback": ""}
        elif action == SESSION_ALLOW:
            confirm_payload = {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": False,
                "feedback": "",
            }
        elif action == ALWAYS_ALLOW:
            # 企业版权限卡不提供「永久记住」；若旧前端或伪造请求仍回传该动作，
            # 降级为会话内记住，避免写回本地 user overlay / approval_overrides。
            confirm_payload = {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": not is_enterprise(),
                "feedback": "",
            }
        elif value in PLAN_EXECUTE_OPTION_VALUES:
            # Web 的"执行"：批准并退出 plan，但本轮不再调模型。真正的执行由前端
            # 紧接着补发的普通消息开启新一轮完成。``plan_execute`` 是额外键，
            # ConfirmPayload 会忽略它，rail 在校验前从原始 dict 读取。
            confirm_payload = {
                "approved": True,
                "auto_confirm": False,
                "feedback": "",
                "plan_execute": True,
            }
        elif value in PLAN_SKIP_OPTION_VALUES:
            # Web 的"跳过"：不退出 plan，也不继续修改，直接结束本轮。
            # ``plan_skip`` 是额外键，ConfirmPayload 会忽略它；
            # PlanApprovalInterruptRail 在校验前从原始 dict 读取该标记。
            from jiuwenswarm.enterprise.config.preferred_language import (
                resolve_preferred_language as _resolve_pref_lang,
            )

            confirm_payload = {
                "approved": False,
                "auto_confirm": False,
                "feedback": custom_input
                or plan_skip_feedback(_resolve_pref_lang()),
                "plan_skip": True,
            }
        elif value in PLAN_REVISE_OPTION_VALUES:
            # Web 的"下一步"：不退出 plan，按修改意见续跑。``plan_revise`` 是额外键，
            # ConfirmPayload 会忽略它；rail 只在看到它时才给假回执包修订前缀。
            # TUI 仍发 ``reject``，不会进这个分支。
            confirm_payload = {
                "approved": False,
                "auto_confirm": False,
                "feedback": custom_input or "用户希望继续规划",
                "plan_revise": True,
            }
        elif action == REJECT:
            feedback = custom_input or (
                "用户希望继续规划" if is_keep_planning_value(value) else "用户拒绝"
            )
            confirm_payload = {"approved": False, "auto_confirm": False, "feedback": feedback}
        elif custom_input:
            # 选项没认出来，但用户填了自由文本，就用文本当反馈继续拒绝。取值仍然
            # 是没解出来的，同样要告警。
            _warn_unrecognised_approval_option(
                "PermissionRail", source, request_id, value, "rejected_with_custom_input"
            )
            confirm_payload = {"approved": False, "auto_confirm": False, "feedback": custom_input}
        else:
            _warn_unrecognised_approval_option(
                "PermissionRail", source, request_id, value, "rejected_as_unknown_option"
            )
            confirm_payload = {"approved": False, "auto_confirm": False, "feedback": f"未知选项: {value}"}

        if source == "permission_interrupt" and _validate_permission_card_alias(request_id, answers):
            # The Smart queue reserves its head by tool call id.
            interactive_input.update(request_id, confirm_payload)
        else:
            address(confirm_payload)
        return interactive_input

    async def _handle_skilldev_request(self, request: AgentRequest) -> AgentResponse | None:
        """处理 SkillDev 相关请求，返回 None 表示不是 SkillDev 请求."""
        if request.req_method not in _SKILLDEV_METHODS:
            return None

        service = self._get_skilldev_service()
        try:
            chunks = []
            async for chunk in service.handle(request):
                chunks.append(chunk)
            final = chunks[-1] if chunks else None
            payload = final.payload if final else {}
        except Exception as exc:
            logger.error("[JiuWenSwarm] skilldev 请求处理失败: %s", exc)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
                metadata=request.metadata,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_skills_request(self, request: AgentRequest) -> AgentResponse | None:
        """处理 Skills 相关请求，返回 None 表示不是 Skills 请求."""
        # skills.sync.diff/package/apply 已收缩出 WS 路由（经 WS 调用会绕过
        # HTTP 层 token 鉴权），但它们仍是合法 ReqMethod——若不在此显式
        # 拒绝，请求会沿 facade 链路落入聊天处理路径，空 query 触发一次
        # 无意义的 LLM 调用（收缩前是干净的 handler 报错）。
        if request.req_method in _SKILL_SYNC_WS_REJECTED:
            message = (
                "skills.sync.diff/package/apply 未开放 WS 调用，"
                "请使用带鉴权的 HTTP /skill-sync/* 接口"
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "code": "SKILL_SYNC_WS_UNSUPPORTED",
                    "error": message,
                    "message": message,
                },
                metadata=request.metadata,
            )
        if request.req_method not in _SKILL_ROUTES:
            return None

        handler_name = _SKILL_ROUTES[request.req_method]
        handler = getattr(self._skill_manager, handler_name)
        try:
            params = dict(request.params) if isinstance(request.params, dict) else {}
            # Identity lives on request.metadata (not business params). Source
            # SPI builders read it via params["_request_metadata"].
            if isinstance(request.metadata, dict):
                params["_request_metadata"] = dict(request.metadata)
            if handler_name in _SKILL_SYNC_HANDLERS:
                # 长生命周期实例先重载磁盘 state（外部流程可能已写
                # local_skills / skill_configs），同步结果才与磁盘一致
                try:
                    self._skill_manager.reload_state()
                except Exception:  # noqa: BLE001
                    logger.warning("[skills] reload state before sync failed")
            if handler_name in (
                "handle_skills_import_local",
                "handle_skills_get",
                "handle_skills_files_get",
                "handle_skills_experience_request",
            ):
                # download_token / 正文图片 token 校验需要绑定当前会话 sid
                params["_session_id"] = str(request.session_id or "").strip()
                if handler_name == "handle_skills_experience_request":
                    params["_channel_id"] = str(request.channel_id or "").strip()
                if handler_name == "handle_skills_files_get" and not params.get("session_id"):
                    params["session_id"] = params["_session_id"]
            if handler_name in {
                "handle_skills_retrieval_status",
                "handle_skills_retrieval_index_build",
            }:
                params.pop("_session_profile", None)
                profile_getter = getattr(
                    self._adapter,
                    "get_skill_retrieval_status_profile",
                    None,
                )
                if callable(profile_getter):
                    profile = profile_getter(request.session_id)
                    if isinstance(profile, dict):
                        params["_session_profile"] = profile
            payload = await handler(params)
            _reload_after_skills = handler_name in [
                "handle_skills_install",
                "handle_skills_import_local",
                "handle_skills_import_upload",
                "handle_skills_toggle",
                "handle_skills_skillnet_install",
                "handle_skills_online_search_install",
                "handle_skills_clawhub_download",
                "handle_skills_team_skills_hub_install",
                "handle_skill_sync_reload",
            ]
            if handler_name == "handle_skill_sync_reload" and not (
                payload.get("applied") or []
            ):
                # 仅当无任何技能实际落盘（web 进程 apply 全部 skipped /
                # 全部安装失败）时才不重建；通知方只在 applied 非空时
                # 发送，此处为防御性兜底。
                _reload_after_skills = False
            if (
                handler_name
                in {
                    "handle_skills_skillnet_install",
                    "handle_skills_online_search_install",
                }
                and payload.get("pending")
            ):
                _reload_after_skills = False
            if payload.get("confirmation_required"):
                _reload_after_skills = False
            if _reload_after_skills:
                await self.create_instance()
                await self._reload_team_skill_rails(request.session_id)
            elif handler_name == "handle_skills_uninstall" and payload.get("success"):
                # 卸载只需轻量刷新 skill rail，不需要全量重建 agent 实例。
                # SkillUseRail 会通过文件系统签名检测到目录删除并自动刷新，
                # 这里主动调用 reload_skills() 确保立即生效，避免延迟到下一次模型调用。
                await self._refresh_skill_rails_after_change()
                await self._reload_team_skill_rails(request.session_id)
            elif handler_name in _SKILL_VISIBILITY_WRITE_HANDLERS and payload.get("success"):
                # 可见性只改 metadata，库内容没变：agent 无需重建，只要让各
                # skill rail 重新读一次 metadata，授权/撤权即刻生效。
                await self._refresh_skill_rails_after_change()
                await self._reload_team_skill_rails(request.session_id)
            elif handler_name == "handle_skills_evolution_save" and payload.get("success"):
                await self._refresh_skill_rails_after_change()
            elif handler_name == "handle_skills_rebuild" and self._is_skills_rebuild_followup(
                payload
            ):
                # 准备（归档、清空 evolutions、拼 prompt）在这次请求里做完。
                # 静默 Agent 没有稳定上限，不能继续占着 Gateway 的 600 秒非流式请求。
                rebuild_id = self._schedule_skills_rebuild_followup(request, payload)
                payload = {
                    "success": True,
                    "pending": True,
                    "rebuild_id": rebuild_id,
                    "name": payload.get("skill_name"),
                    "status": "running",
                }
            elif handler_name == "handle_skills_create_from_knowledge":
                if self._is_skills_create_from_knowledge_followup(payload):
                    payload = await self._run_skills_create_from_knowledge_silent(
                        request, payload
                    )
                    if payload.get("success"):
                        await self.create_instance()
                        await self._reload_team_skill_rails(request.session_id)
        except Exception as exc:
            logger.error("[JiuWenSwarm] skills 请求处理失败: %s", exc)
            err_payload: dict = {"error": str(exc), "message": str(exc)}
            code = getattr(exc, "code", None)
            if isinstance(code, str) and code.strip():
                err_payload["code"] = code.strip()
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=err_payload,
                metadata=request.metadata,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_session_asset_request(self, request: AgentRequest) -> AgentResponse | None:
        """Handle task-asset requests (session.assets.*); None means not one of them."""
        if request.req_method not in _SESSION_ASSET_ROUTES:
            return None
        handler = getattr(self._session_asset_manager, _SESSION_ASSET_ROUTES[request.req_method])
        params = dict(request.params) if isinstance(request.params, dict) else {}
        params.setdefault("session_id", request.session_id or "")
        try:
            payload = await handler(params)
        except Exception as exc:
            code = getattr(exc, "code", None)
            if not isinstance(code, str):
                logger.error("[JiuWenSwarm] session.assets request failed: method=%s error=%s", request.req_method, exc)
            err_payload: dict = {"error": str(exc), "message": str(exc)}
            if isinstance(code, str) and code.strip():
                err_payload["code"] = code.strip()
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=err_payload,
                metadata=request.metadata,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_assets_package_request(self, request: AgentRequest) -> AgentResponse | None:
        """Handle unified asset transfer requests (assets.export / assets.import);
        None means not one of them."""
        if request.req_method not in (ReqMethod.ASSETS_EXPORT, ReqMethod.ASSETS_IMPORT):
            return None
        from jiuwenswarm.server.runtime.assets import service
        from jiuwenswarm.server.runtime.assets.errors import converge_error_payload

        params = dict(request.params) if isinstance(request.params, dict) else {}
        try:
            # 打包/解包为同步磁盘操作，移出事件循环；与 HTTP 北向
            # （dispatch.HANDLERS → handlers/assets.py）共用同一编排层。
            if request.req_method == ReqMethod.ASSETS_EXPORT:
                payload = await asyncio.to_thread(
                    service.export_asset,
                    params,
                    session_id=str(request.session_id or ""),
                    user_id=str(request.user_id or ""),
                )
            else:
                payload = await asyncio.to_thread(service.import_asset, params)
        except Exception as exc:  # noqa: BLE001 入口统一收敛，异常不出栈
            err_payload = converge_error_payload(exc)
            log = logger.error if err_payload.get("code") == "INTERNAL_ERROR" else logger.warning
            log(
                "[JiuWenSwarm] assets request rejected: method=%s code=%s error=%s",
                request.req_method, err_payload.get("code"), err_payload.get("error"),
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=err_payload,
                metadata=request.metadata,
            )
        # 不打 payload 内容：导出成功响应携带含下载 token 的 URL，不入日志。
        logger.info("[JiuWenSwarm] %s ok", request.req_method)
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    @staticmethod
    def _is_skills_rebuild_followup(payload: Any) -> bool:
        """判断 skills.rebuild 响应是否需要静默 follow-up."""
        if not isinstance(payload, dict):
            return False
        return payload.get("result_type") == "followup" and bool(payload.get("success"))

    @staticmethod
    def _is_skills_create_from_knowledge_followup(payload: Any) -> bool:
        """判断 skills.create_from_knowledge 响应是否需要静默 follow-up."""
        if not isinstance(payload, dict):
            return False
        return payload.get("result_type") == "followup" and bool(payload.get("success"))

    def _schedule_skills_rebuild_followup(
        self,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> str:
        """登记重建任务并在后台跑静默 Agent。调用方立刻拿到 rebuild_id。"""
        from jiuwenswarm.server.runtime.skill.skill_manager import (
            note_rebuild_live,
            rebuild_heartbeat_now,
            remember_rebuild_task,
            write_rebuild_job,
        )

        target = payload.get("rebuild_target") if isinstance(payload.get("rebuild_target"), dict) else {}
        raw_dir = str(target.get("skill_dir") or "").strip()
        skill_dir = Path(raw_dir) if raw_dir else None
        if skill_dir is not None and not skill_dir.is_dir():
            skill_dir = None
        rebuild_id = uuid.uuid4().hex
        note_rebuild_live(rebuild_id, True)
        write_rebuild_job(
            skill_dir,
            {
                "rebuild_id": rebuild_id,
                "status": "running",
                "name": str(payload.get("skill_name") or ""),
                "code": "",
                "detail": "",
                "heartbeat_at": rebuild_heartbeat_now(),
            },
        )
        task = asyncio.create_task(
            self._finish_skills_rebuild_job(rebuild_id, skill_dir, request, payload),
            name=f"skills-rebuild-{rebuild_id[:8]}",
        )
        remember_rebuild_task(rebuild_id, task)
        return rebuild_id

    async def _finish_skills_rebuild_job(
        self,
        rebuild_id: str,
        skill_dir: Path | None,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> None:
        """后台跑完静默改写后才把任务写成 done。失败只记在任务上，不再回写原 RPC。"""
        from jiuwenswarm.server.runtime.skill.skill_manager import (
            note_rebuild_live,
            pop_rebuild_task,
            pulse_rebuild_heartbeat,
            write_rebuild_job,
        )

        job = {
            "rebuild_id": rebuild_id,
            "name": str(payload.get("skill_name") or ""),
            "code": "",
            "detail": "",
        }
        stop_heartbeat = asyncio.Event()
        heartbeat = asyncio.create_task(
            pulse_rebuild_heartbeat(rebuild_id, skill_dir, stop_heartbeat),
            name=f"skills-rebuild-heartbeat-{rebuild_id[:8]}",
        )
        try:
            await self._run_skills_rebuild_followup(request, payload)
            write_rebuild_job(skill_dir, {**job, "status": "done", "success": True})
        except _skill_symbol("SkillRpcError") as exc:
            write_rebuild_job(
                skill_dir,
                {
                    **job,
                    "status": "failed",
                    "success": False,
                    "code": exc.code,
                    "detail": exc.message,
                },
            )
        except Exception as exc:
            logger.exception(
                "[JiuWenSwarm] skills.rebuild 静默 Agent 失败: request_id=%s skill=%s",
                request.request_id,
                payload.get("skill_name"),
            )
            write_rebuild_job(
                skill_dir,
                {
                    **job,
                    "status": "failed",
                    "success": False,
                    "code": "SKILL_REBUILD_FAILED",
                    "detail": f"rebuild Agent 失败: {exc}",
                },
            )
        finally:
            stop_heartbeat.set()
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
            note_rebuild_live(rebuild_id, False)
            pop_rebuild_task(rebuild_id)

    async def _run_skills_rebuild_followup(
        self,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> None:
        """静默执行 rebuild Agent follow-up，并按版本目标同步 workspace / 版本副本.

        不经外层 process_message_stream（避免写用户会话 history / 推 UI），
        直接走 adapter.process_message_stream_impl，并使用临时 session 隔离 checkpointer。
        """
        followup = str(payload.get("followup_prompt") or "").strip()
        if not followup:
            raise _skill_symbol("SkillRpcError")("SKILL_REBUILD_FAILED", "evolve_rebuild follow-up prompt 为空")

        target = payload.get("rebuild_target") if isinstance(payload.get("rebuild_target"), dict) else {}
        skill_dir_raw = str(target.get("skill_dir") or "").strip()
        content_root_raw = str(target.get("content_root") or "").strip()
        swap_workspace = bool(target.get("swap_workspace"))
        is_default = bool(target.get("is_default"))
        skill_dir = Path(skill_dir_raw) if skill_dir_raw else None
        content_root = Path(content_root_raw) if content_root_raw else None
        should_write_back = is_default or swap_workspace

        workspace_backup: Path | None = None
        try:
            if swap_workspace and skill_dir is not None and content_root is not None:
                # 非默认版本：临时把版本 mid-state 放到 workspace，供 Agent 按 skill 名改写
                workspace_backup = Path(tempfile.mkdtemp(prefix="skill-rebuild-ws-bak-"))
                for child in list(skill_dir.iterdir()):
                    if child.name == ARCHIVE_DIRNAME:
                        continue
                    dest = workspace_backup / child.name
                    if child.is_dir() and not child.is_symlink():
                        shutil.copytree(child, dest)
                    elif child.is_file():
                        shutil.copy2(child, dest)
                self._skill_manager.sync_workspace_from_version_content(skill_dir, content_root)

            params = dict(request.params) if isinstance(request.params, dict) else {}
            params["query"] = followup
            params["log_as_user"] = False
            params.setdefault("mode", params.get("mode") or "agent")

            metadata = dict(request.metadata) if isinstance(request.metadata, dict) else {}
            metadata["skills_rebuild_silent"] = True

            # Windows 禁止路径分量含 ':'；用 '-' 隔离，避免 sessions 目录 mkdir 失败。
            raw_rid = str(request.request_id or "").strip() or "anon"
            safe_rid = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_rid).strip("._-") or "anon"
            rebuild_session_id = f"skills-rebuild-{safe_rid}"
            chat_request = AgentRequest(
                request_id=f"{request.request_id}-rebuild-followup",
                channel_id=request.channel_id,
                session_id=rebuild_session_id,
                chat_id=request.chat_id,
                req_method=ReqMethod.CHAT_SEND,
                params=params,
                is_stream=True,
                timestamp=request.timestamp,
                metadata=metadata,
            )
            adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(chat_request))
            inputs, _, _ = await self._build_inputs_async(chat_request)
            silent_token = SKILLS_REBUILD_SILENT.set(True)
            try:
                async for _chunk in adapter.process_message_stream_impl(chat_request, inputs):
                    pass
            finally:
                SKILLS_REBUILD_SILENT.reset(silent_token)

            if skill_dir is not None and content_root is not None and should_write_back:
                # Agent 改写 workspace 后回写目标版本副本
                self._skill_manager.copy_workspace_business_to_version(skill_dir, content_root)
                version = target.get("version")
                if isinstance(version, str) and version.strip():
                    from jiuwenswarm.server.runtime.skill.archive_store import (
                        touch_version_metadata,
                    )

                    touch_version_metadata(skill_dir, version.strip())
            await self._refresh_skill_rails_after_change()
        finally:
            if workspace_backup is not None and skill_dir is not None:
                try:
                    for child in list(skill_dir.iterdir()):
                        if child.name == ARCHIVE_DIRNAME:
                            continue
                        if child.is_dir() and not child.is_symlink():
                            shutil.rmtree(child, ignore_errors=True)
                        else:
                            child.unlink(missing_ok=True)
                    for child in workspace_backup.iterdir():
                        dest = skill_dir / child.name
                        if child.is_dir() and not child.is_symlink():
                            shutil.copytree(child, dest)
                        elif child.is_file():
                            shutil.copy2(child, dest)
                finally:
                    shutil.rmtree(workspace_backup, ignore_errors=True)

    @staticmethod
    def _coerce_optional_str_list(raw: Any) -> list[str]:
        if not isinstance(raw, list):
            return []
        return [str(item).strip() for item in raw if str(item).strip()]

    @staticmethod
    def _build_skills_knowledge_followup_request(
        request: AgentRequest,
        *,
        followup: str,
        skills: list[str],
        trusted_dirs: list[str],
        input_file: str,
    ) -> AgentRequest:
        params = dict(request.params) if isinstance(request.params, dict) else {}
        params["query"] = followup
        params["log_as_user"] = False
        params.setdefault("mode", params.get("mode") or "agent")
        params["skills"] = skills
        if trusted_dirs:
            params["trusted_dirs"] = trusted_dirs
        if input_file:
            params["files"] = {
                "uploaded_documents": [
                    {"path": input_file, "filename": Path(input_file).name}
                ]
            }
        param_metadata = (
            params.get("metadata") if isinstance(params.get("metadata"), dict) else {}
        )
        params["metadata"] = {
            **param_metadata,
            "scene": "create_skill",
        }

        metadata = dict(request.metadata) if isinstance(request.metadata, dict) else {}
        metadata["skills_create_from_knowledge_silent"] = True
        metadata["scene"] = "create_skill"

        # Windows 禁止路径分量含 ':'；用 '-' 隔离，避免 sessions 目录 mkdir 失败。
        raw_rid = str(request.request_id or "").strip() or "anon"
        safe_rid = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_rid).strip("._-") or "anon"
        return AgentRequest(
            request_id=f"{request.request_id}-knowledge-followup",
            channel_id=request.channel_id,
            session_id=f"skills-knowledge-{safe_rid}",
            chat_id=request.chat_id,
            req_method=ReqMethod.CHAT_SEND,
            params=params,
            is_stream=True,
            timestamp=request.timestamp,
            metadata=metadata,
        )

    @staticmethod
    def _cleanup_knowledge_upload_file(input_file: str) -> None:
        if not input_file:
            return
        try:
            path = Path(input_file)
            if path.is_file() and "jiuwenswarm_knowledge_upload_" in str(path.parent):
                shutil.rmtree(path.parent, ignore_errors=True)
        except OSError:
            pass

    async def _run_skills_create_from_knowledge_silent(
        self,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """静默执行知识转 Skill：隔离临时目录生成 → 校验 → 安装到 workspace."""
        followup = str(payload.get("followup_prompt") or "").strip()
        output_dir = str(payload.get("output_dir") or "").strip()
        if not followup or not output_dir:
            raise _skill_symbol("SkillRpcError")(
                "SKILL_INVALID_PACKAGE",
                "create-from-knowledge follow-up 参数不完整",
            )

        skills = self._coerce_optional_str_list(payload.get("skills"))
        trusted_dirs = self._coerce_optional_str_list(payload.get("trusted_dirs"))
        input_file = str(payload.get("input_file") or "").strip()
        skills_root = Path(self._skill_manager.skills_dir)
        before_names = set(self._skill_manager.list_installed_skill_dir_names())

        try:
            chat_request = self._build_skills_knowledge_followup_request(
                request,
                followup=followup,
                skills=skills,
                trusted_dirs=trusted_dirs,
                input_file=input_file,
            )
            adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(chat_request))
            inputs, _, _ = await self._build_inputs_async(chat_request)
            # 静默流里的错误会被 finalize 的阶段错误覆盖（如"缺少 SKILL.md"），
            # 保留首个 chat.error 原文，便于把真实原因透传给调用方。
            stream_error = ""
            async for _chunk in adapter.process_message_stream_impl(chat_request, inputs):
                chunk_payload = getattr(_chunk, "payload", None)
                if (
                    not stream_error
                    and isinstance(chunk_payload, dict)
                    and chunk_payload.get("event_type") == "chat.error"
                ):
                    stream_error = str(chunk_payload.get("error") or "").strip()
                    logger.error(
                        "[JiuWenSwarm] 知识转技能静默流返回错误: %s", stream_error
                    )

            after_names = set(self._skill_manager.list_installed_skill_dir_names())
            skip_names = {
                "_marketplace",
                "workswarm-builtin",
                "_pending_knowledge",
                "skill-omni-creation",
                "skill-creator",
                "skill-creator-normal",
                "swarmskill-creator",
                "agent-creator",
                "agent-group-creator",
                "plugin-creator",
            }
            workspace_candidates = [
                skills_root / name
                for name in sorted(after_names - before_names)
                if name not in skip_names
            ]
            finalize_task = asyncio.create_task(
                asyncio.to_thread(
                    self._skill_manager.finalize_create_from_knowledge,
                    output_dir,
                    workspace_candidates=workspace_candidates,
                    existing_skill_names=before_names,
                )
            )
            try:
                result = await asyncio.shield(finalize_task)
            except asyncio.CancelledError:
                try:
                    await finalize_task
                except Exception as exc:
                    logger.warning(
                        "skills.create_from_knowledge finalize failed during cancellation: %s",
                        exc,
                    )
                raise
            except _skill_symbol("SkillRpcError") as exc:
                if stream_error:
                    raise _skill_symbol("SkillRpcError")(
                        exc.code, f"{exc.message} ({stream_error})"
                    ) from exc
                raise
            if result.get("success"):
                await self._refresh_skill_rails_after_change()
            return result
        finally:
            shutil.rmtree(output_dir, ignore_errors=True)
            self._cleanup_knowledge_upload_file(input_file)

    async def _handle_plugins_request(self, request: AgentRequest) -> AgentResponse | None:
        """处理 Plugin 相关请求，返回 None 表示不是 Plugin 请求."""
        if request.req_method not in _PLUGIN_ROUTES:
            return None

        handler_name = _PLUGIN_ROUTES[request.req_method]
        handler = getattr(self._skill_manager, handler_name)
        try:
            payload = await handler(request.params)
            # install / uninstall / reload 之后重建 Agent 实例
            _reload_after = handler_name in [
                "handle_plugins_install",
                "handle_plugins_uninstall",
                "handle_plugins_reload",
            ]
            if _reload_after:
                await self.create_instance()
        except Exception as exc:
            logger.error("[JiuWenSwarm] plugins 请求处理失败: %s", exc)
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc)},
                metadata=request.metadata,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_package_catalog_request(self, request: AgentRequest) -> AgentResponse | None:
        """Route catalog / lifecycle ReqMethods to package_manager and wrap AgentResponse."""
        method = request.req_method
        if method not in _PACKAGE_ROUTES:
            return None
        params = request.params if isinstance(request.params, dict) else {}
        # Frontend contract uses `id`; accept legacy `name` as alias.
        name = params.get("id") if params.get("id") not in (None, "") else params.get("name")
        try:
            if method == ReqMethod.AGENT_GROUPS_LIST:
                cards = await package_manager.list_agent_groups_with_hub(params)
                payload: dict[str, Any] = {"agentGroups": cards}
                if hasattr(cards, "cache"):
                    payload["cache"] = cards.cache
            elif method == ReqMethod.AGENT_GROUPS_SHOW:
                group = await package_manager.show_agent_group_with_hub(str(name or ""))
                if group is None:
                    raise ValueError(f"agent_group not found: {name!r}")
                payload = {"group": group}
            elif method == ReqMethod.AGENT_GROUPS_FILE_LIST:
                payload = {
                    "tree": await package_manager.list_agent_group_files_with_hub(str(name or ""))
                }
            elif method == ReqMethod.AGENT_GROUPS_FILE_READ:
                payload = await package_manager.read_agent_group_file_with_hub(
                    str(name or ""), str(params.get("path", ""))
                )
            elif method == ReqMethod.AGENT_GROUPS_CREATE:
                payload = package_manager.create_agent_group(params)
            elif method == ReqMethod.AGENT_GROUPS_IMPORT_LOCAL:
                payload = package_manager.import_agent_group(params)
            elif method == ReqMethod.AGENT_GROUPS_INSTALL:
                await asyncio.wait_for(
                    package_manager.install_agent_group_with_hub(params),
                    timeout=220,
                )
                payload = {}
            elif method == ReqMethod.AGENT_GROUPS_UNINSTALL:
                from jiuwenswarm.server.runtime.organization_packages import (
                    uninstall_organization_agent_group,
                )

                await uninstall_organization_agent_group(params)
                payload = {}
            elif method == ReqMethod.AGENT_TEMPLATES_LIST:
                cards = await package_manager.list_agent_templates_with_hub(params)
                payload = {"templates": cards}
                if hasattr(cards, "cache"):
                    payload["cache"] = cards.cache
            elif method == ReqMethod.AGENT_TEMPLATES_SHOW:
                card = await package_manager.show_agent_template_with_hub(
                    str(name or "")
                )
                if card is None:
                    raise ValueError(f"agent_template not found: {name!r}")
                payload = {"template": card}
            elif method == ReqMethod.AGENT_TEMPLATES_FILE_LIST:
                payload = {
                    "tree": await package_manager.list_agent_template_files_with_hub(
                        str(name or "")
                    )
                }
            elif method == ReqMethod.AGENT_TEMPLATES_FILE_READ:
                payload = await package_manager.read_agent_template_file_with_hub(
                    str(name or ""), str(params.get("path", ""))
                )
            elif method == ReqMethod.PLUGIN_PACKAGES_LIST:
                cards = await package_manager.list_plugin_packages_with_hub(params)
                payload = {"packages": cards}
                if hasattr(cards, "cache"):
                    payload["cache"] = cards.cache
            elif method == ReqMethod.PLUGIN_PACKAGES_SHOW:
                card = await package_manager.show_plugin_package_with_hub(
                    str(name or "")
                )
                if card is None:
                    raise ValueError(f"plugin not found: {name!r}")
                payload = {"package": card}
            elif method == ReqMethod.AGENT_TEMPLATES_INSTALL:
                ok, payload = await asyncio.wait_for(
                    package_manager.install_equipment_from_hub_gated("agent_templates", params),
                    timeout=120,
                )
                if not ok:
                    return AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload=payload,
                        metadata=request.metadata,
                    )
            elif method == ReqMethod.PLUGIN_PACKAGES_INSTALL:
                ok, payload = await asyncio.wait_for(
                    package_manager.install_equipment_from_hub_gated(
                        "plugin_packages", params,
                        before_replace=self._prepare_live_plugin_replacement,
                    ),
                    timeout=120,
                )
                if not ok:
                    return AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=False,
                        payload=payload,
                        metadata=request.metadata,
                    )
            elif method == ReqMethod.AGENT_TEMPLATES_UNINSTALL:
                runtime_name = package_manager.resolve_equipment_runtime_id("agent_templates", name)
                unload_live = getattr(self, "_unload_live_equipment", None)
                if unload_live is not None:
                    await unload_live("agent_templates", runtime_name)
                payload = package_manager.uninstall_equipment_with_notice(
                    "agent_templates", params
                )
                await _revoke_template_memory(runtime_name)
            elif method == ReqMethod.PLUGIN_PACKAGES_UNINSTALL:
                unload_live = getattr(self, "_unload_live_equipment", None)
                if unload_live is not None:
                    runtime_name = package_manager.resolve_equipment_runtime_id(
                        "plugin_packages", name
                    )
                    await unload_live("plugin_packages", runtime_name)
                payload = package_manager.uninstall_equipment_with_notice(
                    "plugin_packages", params
                )
            elif method == ReqMethod.AGENT_TEMPLATES_IMPORT_LOCAL:
                payload = package_manager.import_agent_template(params)
            elif method == ReqMethod.AGENT_TEMPLATES_UPDATE:
                # 先卸载已加载到运行会话的模板，使本次更新对当前会话立即生效；
                # 否则 _load_agent_template_for_request 的版本比对会命中旧 record
                # （本地包 manifest 不写 version 键，恒 ""==""→True）而不重载。
                unload_live = getattr(self, "_unload_live_equipment", None)
                if unload_live is not None:
                    runtime_name = package_manager.resolve_equipment_runtime_id(
                        "agent_templates", name
                    )
                    await unload_live("agent_templates", runtime_name)
                getattr(package_manager, _PACKAGE_ROUTES[method])(params)
                payload = {}
            elif method == ReqMethod.AGENT_TEMPLATES_DELETE:
                runtime_name = package_manager.resolve_equipment_runtime_id("agent_templates", name)
                unload_live = getattr(self, "_unload_live_equipment", None)
                if unload_live is not None:
                    await unload_live("agent_templates", runtime_name)
                package_manager.delete_agent_template(params)
                payload = {}
                await _revoke_template_memory(runtime_name)
            elif method == ReqMethod.PLUGIN_PACKAGES_IMPORT_LOCAL:
                payload = await package_manager.import_plugin_package_checked(params)
            else:
                # lifecycle: create → ok + {}
                getattr(package_manager, _PACKAGE_ROUTES[method])(params)
                payload = {}
        except Exception as exc:
            from jiuwenswarm.server.runtime.marketplace.hub_catalog_cache import (
                invalidate_hub_catalog,
            )
            from jiuwenswarm.server.runtime.marketplace.hub_client import (
                HubNotFoundError,
            )
            error_payload = {"error": "安装超时，请稍后重试" if isinstance(exc, asyncio.TimeoutError) else str(exc)}
            if isinstance(exc, HubNotFoundError):
                kind = "agent_template" if method.value.startswith("agent_templates.") else "plugin"
                invalidate_hub_catalog(kind)
                error_payload["code"] = "HUB_ASSET_NOT_FOUND"
            logger.warning("[extension_package_manager] request %s failed: %s", method, exc)
            error_code = getattr(exc, "code", None)
            if method in _AGENT_GROUP_PACKAGE_METHODS and not isinstance(error_code, str):
                error_code = "AGENT_GROUP_REQUEST_FAILED"
            if isinstance(error_code, str) and error_code:
                error_payload["code"] = error_code
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload=error_payload,
                metadata=request.metadata,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _process_interrupt(self, request: AgentRequest) -> AgentResponse:
        """处理 interrupt 请求.

        根据 intent 分流：
        - pause: 暂停 ReAct 循环（不取消任务）
        - resume: 恢复已暂停的 ReAct 循环
        - cancel: 取消当前 session 正在运行的任务
        - supplement: 取消当前任务但保留 todo

        Args:
            request: AgentRequest，params 中可包含：
                - intent: 中断意图 ('pause' | 'cancel' | 'resume' | 'supplement')
                - new_input: 新的用户输入（用于切换任务）

        Returns:
            AgentResponse 包含 interrupt_result 事件数据
        """
        intent = request.params.get("intent", "cancel")
        session_id = self._session_manager.get_session_id(request.session_id)
        is_team_mode = is_team_params(request.params if isinstance(request.params, dict) else None)

        if is_team_mode:
            return await self._process_team_interrupt(
                request=request,
                intent=intent,
                session_id=session_id,
            )

        adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
        external_session_checker = getattr(
            adapter,
            "is_external_harness_session",
            None,
        )
        is_external_session = bool(
            callable(external_session_checker)
            and external_session_checker(request.session_id)
        )

        if intent == "pause":
            # 暂停：不取消任务，只暂停 ReAct 循环
            return await adapter.process_interrupt(request)

        if intent == "resume":
            # 恢复：恢复 ReAct 循环
            return await adapter.process_interrupt(request)

        if intent == "supplement":
            # 取消当前 session 的任务
            response = await adapter.process_interrupt(request)
            if is_external_session:
                return response
            await self._session_manager.cancel_session_task(session_id, "interrupt(supplement): ")
            return response

        # cancel: 先调用 adapter.process_interrupt（此时 session 仍在 _active_session_ids 中，
        # guard 能通过），再 cancel_session_task（其 finally 会把 session 从 _active_session_ids 移除）。
        # 顺序不能反，否则 process_interrupt 的 session guard 会误判为 "not active" 而跳过 abort。
        response = await adapter.process_interrupt(request)
        if is_external_session:
            return response
        await self._cancel_team_work_for_session(
            session_id,
            request.channel_id,
            log_prefix=f"interrupt(intent={intent}): ",
        )
        await self._session_manager.cancel_session_task(
            session_id,
            f"interrupt(intent={intent}): ",
            wait_timeout=5.0,
        )
        return response

    @staticmethod
    def _build_interrupt_result_response(
        request: AgentRequest,
        *,
        intent: str,
        success: bool,
        message: str,
        work_stopped: bool | None = None,
        resumable: bool | None = None,
        outcome: str | None = None,
        has_active_task: bool | None = None,
    ) -> AgentResponse:
        payload: dict[str, object] = {
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": success,
            "message": message,
        }
        if work_stopped is not None:
            payload["work_stopped"] = work_stopped
        if resumable is not None:
            payload["resumable"] = resumable
        if outcome is not None:
            payload["outcome"] = outcome
        if has_active_task is not None:
            payload["has_active_task"] = has_active_task
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _process_team_interrupt(
        self,
        *,
        request: AgentRequest,
        intent: str,
        session_id: str,
    ) -> AgentResponse:
        """Handle interrupt requests for Team mode.

        Team runtime is persistent and owned by openjiuwen Runner pool. For team sessions:
        - pause stops the foreground stream and parks the runtime in paused state
          via Runner.pause_agent_team, allowing same-session resume.
        - cancel removes the runtime from Runner pool via Runner.stop_agent_team,
          preventing pool/DB inconsistency for subsequent sessions.
        - resume is not a first-class runtime action. Users should send the next
          message directly to continue a paused session.
        """
        from jiuwenswarm.agents.harness.team import get_team_manager
        from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult
        from jiuwenswarm.extensions.video_duplex.backend.tasks.design_execution import control_target

        voice_round = control_target(request)

        team_manager = get_team_manager(request.channel_id)
        reason = f"interrupt(intent={intent}): "

        if intent == "resume":
            return self._build_interrupt_result_response(
                request,
                intent=intent,
                success=True,
                message="团队暂停后，直接发送下一条消息即可继续。",
            )

        if intent in {"pause", "cancel"}:
            if intent == "pause":
                from jiuwenswarm.runtime.session.model import (
                    TEAM_PAUSE_FENCE_GENERATION_PARAM,
                    TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM,
                )

                # A pause reaching this legacy leg after the Runtime lifecycle
                # already refused must stay bound to the generation and the
                # rounds the user paused, never to a newer round. An absent
                # fence key means the Runtime had no snapshot (no fence info);
                # an empty list means nothing was live when it snapshotted, so
                # any active round is newer and the fence must refuse it.
                fence_params = request.params if isinstance(request.params, dict) else {}
                fence_generation = fence_params.get(TEAM_PAUSE_FENCE_GENERATION_PARAM)
                fence_request_ids = fence_params.get(TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM)
                fenced = isinstance(fence_request_ids, (list, tuple, set, frozenset))
                pause_result = await team_manager.pause_session_runtime(
                    session_id,
                    reason=reason,
                    generation=fence_generation if isinstance(fence_generation, int) else None,
                    expected_request_ids=(
                        frozenset(str(item) for item in fence_request_ids)
                        if fenced
                        else None
                    ),
                )
                if not isinstance(pause_result, PauseSessionResult):
                    # Defensive: older stubs may still return bool.
                    pause_result = (
                        PauseSessionResult(
                            work_stopped=True,
                            resumable=True,
                            outcome="parked",
                        )
                        if pause_result
                        else PauseSessionResult(
                            work_stopped=False,
                            resumable=False,
                            outcome="failed",
                        )
                    )
                if not pause_result.work_stopped and fenced:
                    # The fence refused the pause: a round admitted after the
                    # snapshot may already own the session, and a session-
                    # keyed task cancel could kill it. Leave that cleanup to
                    # the newer round's own lifecycle.
                    logger.info(
                        "[JiuWenSwarm] fenced team pause refused, skip session task cancel: "
                        "session_id=%s reason=%s",
                        session_id,
                        reason,
                    )
                else:
                    # Runtime retains pure observation subscriptions and broadcasts
                    # completion after the cancelled business response streams exit.
                    await self._session_manager.cancel_session_task(
                        session_id,
                        reason,
                        wait_timeout=5.0,
                    )
                if pause_result.resumable:
                    message = "团队已暂停"
                else:
                    message = "当前没有可暂停的团队任务"
                return self._build_interrupt_result_response(
                    request,
                    intent=intent,
                    success=pause_result.success,
                    message=message,
                    work_stopped=pause_result.work_stopped,
                    resumable=pause_result.resumable,
                    outcome=pause_result.outcome,
                    has_active_task=pause_result.resumable,
                )

            # 断连兜底（client_disconnect）→ pause_all 保账本（可冷启动续跑）；用户主动终止 → stop_all 落 seal。
            metadata = request.metadata if isinstance(request.metadata, dict) else {}
            cancel_source = metadata.get(E2A_INTERNAL_CANCEL_SOURCE_KEY)
            workflow_disposition = (
                "pause"
                if cancel_source == E2A_CANCEL_SOURCE_CLIENT_DISCONNECT
                else "stop"
            )
            cancelled = await team_manager.cancel_session_runtime(
                session_id, reason=reason, workflow_disposition=workflow_disposition
            )
            if workflow_disposition == "stop":
                from jiuwenswarm.enterprise.team.session_live import (
                    stop_team_session_live,
                )

                await stop_team_session_live(session_id, drop_queued=True)
            await self._session_manager.cancel_session_task(
                session_id,
                reason,
                wait_timeout=5.0,
            )
            message = "团队当前执行已结束" if cancelled else "当前没有可取消的团队任务"
            if voice_round is not None and cancelled:
                await voice_round.settle(cancelled=True)
            return self._build_interrupt_result_response(
                request,
                intent=intent,
                success=bool(cancelled),
                message=message,
            )

        return self._build_interrupt_result_response(
            request,
            intent=intent,
            success=False,
            message=f"团队模式暂不支持中断意图: {intent}",
        )

    async def _cancel_team_work_for_session(
        self,
        session_id: str,
        channel_id: str | None = None,
        log_prefix: str = "",
    ) -> bool:
        """终止当前 session 的 Team runtime（若存在）。"""
        from jiuwenswarm.agents.harness.team import get_team_manager

        try:
            team_manager = get_team_manager(channel_id)
            return await team_manager.terminate_session_runtime(session_id, reason=log_prefix)
        except Exception:
            logger.exception(
                "[JiuWenSwarm] failed to terminate team runtime: session_id=%s",
                session_id,
            )
            return False

    @staticmethod
    def _is_team_plan_confirm_answer(params: dict[str, Any]) -> bool:
        """Return True for structured team.plan approval answers."""
        request_id = str(params.get("request_id") or "").strip()
        answers = params.get("answers")
        if not request_id or not isinstance(answers, list) or not answers:
            return False

        source = str(params.get("source") or "").strip()
        if source != "confirm_interrupt":
            return False
        if str(params.get("plan_approval_kind") or "").strip() != "plan_approval":
            return False
        if "plan_content" not in params:
            return False
        plan_language = str(params.get("plan_language") or "").strip().lower()
        return plan_language in {"cn", "en"}

    @history_context_request
    async def process_message(self, request: AgentRequest) -> AgentResponse:
        """Process a request through the facade-owned Session scheduler."""
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import bind_request_subject
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_preferred_language_memo,
            current_preferred_language_user_id,
            framework_language_from_params,
        )

        with bind_request_subject(request.metadata):
            async with bind_preferred_language(request) as preferred_lang:
                with bind_preferred_language_memo(
                    user_id=current_preferred_language_user_id(),
                    language=framework_language_from_params(
                        request.params, preferred_lang
                    ),
                ):
                    return await self._process_message(
                        request, schedule_session=True
                    )

    async def execute_message(self, request: AgentRequest) -> AgentResponse:
        """Execute one request when scheduling is owned by AgentRuntime."""
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import bind_request_subject
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_preferred_language_memo,
            current_preferred_language_user_id,
            framework_language_from_params,
        )

        with bind_request_subject(request.metadata):
            async with bind_preferred_language(request) as preferred_lang:
                with bind_preferred_language_memo(
                    user_id=current_preferred_language_user_id(),
                    language=framework_language_from_params(
                        request.params, preferred_lang
                    ),
                ):
                    return await self._process_message(
                        request, schedule_session=False
                    )

    async def _process_message(
        self,
        request: AgentRequest,
        *,
        schedule_session: bool,
    ) -> AgentResponse:
        """处理非流式请求.

        支持多 session 并发执行，同 session 内任务按先进后出顺序执行.
        """
        if request.req_method == ReqMethod.CHAT_CANCEL:
            return await self._process_interrupt(request)

        if request.req_method == ReqMethod.CHAT_ANSWER:
            if (request.channel_id == "video_tool" and (request.params or {}).get("mode") == "team.design"
                    and (request.params or {}).get("managed_task_request")):
                from jiuwenswarm.extensions.video_duplex.backend.tasks.design_execution import answer_design_task

                return await answer_design_task(request, self._build_inputs)
            adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
            validator = getattr(
                adapter, "validate_auto_permission_workspace_request", None
            )
            if callable(validator):
                validator(request)
            return await adapter.handle_user_answer(request)

        if request.req_method == ReqMethod.CHAT_SWARMFLOW_REPLY:
            adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
            response = await adapter.handle_swarmflow_reply(request)
            if response.ok:
                try:
                    await _persist_swarmflow_answer_history(
                        request,
                        self._session_manager.get_session_id(request.session_id),
                        response,
                    )
                except Exception:
                    # The receipt owns the reply outcome: a failed history write
                    # must not surface as the turn's error, which would also skip
                    # the runtime's settle of the answered interaction.
                    logger.warning(
                        "[JiuWenSwarm] swarmflow answer history write failed; "
                        "keeping the reply receipt: session_id=%s request_id=%s",
                        request.session_id,
                        request.request_id,
                        exc_info=True,
                    )
            return response

        # Non-stream goal command (GET, PAUSE, CLEAR)
        if request.req_method == ReqMethod.COMMAND_GOAL:
            try:
                adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
                params = request.params if isinstance(request.params, dict) else {}
                action = params.get("action", "get")
                session_id = self._session_manager.get_session_id(request.session_id)
                logger.info(
                    "[Goal] COMMAND_GOAL received: request_id=%s action=%s "
                    "resolved_session_id=%s",
                    request.request_id, action, session_id,
                )
                # Pass protocol fields straight to the Goal capability adapter.
                goal_result = await adapter.handle_goal_command_structured(params, session_id)
                if goal_result is not None:
                    result_type = goal_result.get("result_type")
                    ok = result_type not in {"goal_error", "goal_confirm_required"}
                    # Only set writes user history (objective as the user turn).
                    # pause / resume / clear / get stay control-only.
                    # 忙碌时与流式路径同一 helper：推迟到上一轮收尾再落盘。
                    if ok and str(action or "").strip().lower() == "set":
                        goal_obj = goal_result.get("goal")
                        record_fn = getattr(adapter, "_record_goal_set_history_if_needed", None)
                        if callable(record_fn):
                            history_result = record_fn(
                                request,
                                action=str(action),
                                result_type=str(result_type) if result_type else None,
                                goal_payload=goal_obj if isinstance(goal_obj, dict) else None,
                            )
                            if inspect.isawaitable(history_result):
                                await history_result
                        else:
                            objective = str(params.get("objective") or "").strip()
                            if objective:
                                goal_id = (
                                    str(goal_obj.get("goal_id") or "").strip() or None
                                    if isinstance(goal_obj, dict)
                                    else None
                                )
                                await _run_history_io(
                                    append_history_record,
                                    session_id=session_id,
                                    request_id=request.request_id,
                                    channel_id=request.channel_id,
                                    role="user",
                                    content=objective,
                                    timestamp=time.time(),
                                    channel_metadata=request.metadata,
                                    mode=params.get("mode", "unknown"),
                                    extra={
                                        "goal_id": goal_id,
                                        "is_goal_objective_message": True,
                                    },
                                )
                    # Keep message for callers that read payload.message; also
                    # mirror into error on failure so Gateway top-level error
                    # forwarding and older clients stay consistent.
                    human_text = goal_result.get("output", goal_result.get("error", ""))
                    payload = {
                        "action": goal_result.get("action", action),
                        "message": human_text,
                        "goal": goal_result.get("goal"),
                        # Keep this field for the existing TUI command
                        # surface; it is a copy of the authoritative goal.
                        "record": goal_result.get("goal"),
                        "cleared_goal": goal_result.get("cleared_goal"),
                        "existing_goal": goal_result.get("existing_goal"),
                        "requested_objective": goal_result.get("requested_objective"),
                        "code": goal_result.get("error_code"),
                    }
                    if not ok and human_text:
                        payload["error"] = human_text
                    return AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=ok,
                        payload=payload,
                        metadata=request.metadata,
                    )
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": "Goal command not handled"},
                    metadata=request.metadata,
                )
            except Exception as exc:
                logger.exception(
                    "[JiuWenSwarm] COMMAND_GOAL 处理失败: request_id=%s error=%s",
                    request.request_id,
                    exc,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": f"Goal command error: {exc}"},
                    metadata=request.metadata,
                )

        # 无状态请求（skills / skilldev / plugins / Skill Graph）不需要 adapter，
        # 在 _ensure_adapter 之前检查，避免触发 adapter 懒初始化。
        # COMMAND_GOAL 已在上方单独处理（其内部按需 ensure），不影响本顺序。
        skilldev_response = await self._handle_skilldev_request(request)
        if skilldev_response is not None:
            return skilldev_response

        skills_response = await self._handle_skills_request(request)
        if skills_response is not None:
            return skills_response

        session_asset_response = await self._handle_session_asset_request(request)
        if session_asset_response is not None:
            return session_asset_response

        assets_package_response = await self._handle_assets_package_request(request)
        if assets_package_response is not None:
            return assets_package_response

        plugins_response = await self._handle_plugins_request(request)
        if plugins_response is not None:
            return plugins_response

        package_catalog_response = await self._handle_package_catalog_request(request)
        if package_catalog_response is not None:
            return package_catalog_response

        adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
        validator = getattr(adapter, "validate_auto_permission_workspace_request", None)
        if callable(validator):
            validator(request)

        heartbeat_response = await adapter.handle_heartbeat(request)
        if heartbeat_response is not None:
            return heartbeat_response

        session_id = self._session_manager.get_session_id(request.session_id)
        if isinstance(request.params, dict):
            restore_chat_send_equipment_params(session_id, request.params)
        from jiuwenswarm.agents.harness.common.recommendation import prompt_suggestion
        prompt_suggestion.forks.request_started(
            session_id,
            person_turn=_person_drove_turn(
                request,
                is_team_mode=(
                    request.params.get("team", False)
                    or is_team_runtime_mode(request.params.get("mode", ""))
                ),
            ),
        )
        query = request.params.get("query", "")
        feedback_scheduled = _session_message_owns_completion(request)
        completion_receipt: Future[None] | None = None
        waiting_for_user = False

        def _schedule_feedback_once(terminal_status: str) -> None:
            nonlocal feedback_scheduled, completion_receipt
            if feedback_scheduled:
                return
            completion_receipt = _complete_history_request(
                session_id,
                request.request_id,
                terminal_status=terminal_status,
            )
            feedback_scheduled = True
            prompt_suggestion.forks.turn_ended(
                session_id, request.request_id, status=terminal_status,
                waiting_for_user=waiting_for_user, completion=completion_receipt,
            )
        # proactive_recommendation 是系统触发的推荐指令（不是用户说的话），不写 user
        # history——否则刷新页面会显示"[主动推荐指令] xxx"这种用户没说过的消息。
        # 配额身份由 bind_request_tenant 信封覆盖整轮请求，此处只刷新策略缓存。
        await _reload_workspace_quota_policies_if_enabled()
        try:
            if _should_record_user_history(request.params):
                try:
                    await _check_user_input_guard(adapter, request, query)
                except InputTooLongError:
                    _schedule_feedback_once("error")
                    raise
                await _run_history_io(
                    append_history_record,
                    session_id=session_id,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    role="user",
                    content=_history_user_content(request.params, query),
                    timestamp=time.time(),
                    extra=_history_user_extra(request.params),
                    channel_metadata=request.metadata,
                    mode=request.params.get("mode", "unknown"),
                )
            # 注：ask_user_answer 的落盘在 deliver_control_input 里——ask_user_interrupt
            # resume 走 control-input 路径，不经过本方法。

            logger.info(
                "[JiuWenSwarm] 处理请求: request_id=%s channel_id=%s session_id=%s sdk=%s",
                request.request_id, request.channel_id, session_id, self._sdk_name,
            )

            try:
                inputs, memory_mode, user_turn = await self._build_inputs_async(request)
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except _TeamPlanApprovalPayloadError as exc:
                _schedule_feedback_once("error")
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(exc)},
                    metadata=request.metadata,
                )
            except Exception:
                _schedule_feedback_once("error")
                raise

            # Session-level MCP enable: reconcile to explicit mcp ∪ equipment
            # connectors before the agent runs. Always pass a list (never None):
            # empty clears selection when neither side contributes names.
            params = request.params if isinstance(request.params, dict) else {}
            try:
                runtime_binding = await self._resolve_runtime_binding_for_request(
                    adapter,
                    request,
                    session_id,
                )
            except (OSError, TypeError, ValueError) as exc:
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(exc)},
                    metadata=request.metadata,
                )
            reconcile_kwargs: dict[str, Any] = {
                "model_name": params.get("model_name"),
                "history_before_request_id": request.request_id,
            }
            if runtime_binding is not None:
                reconcile_kwargs["runtime_binding"] = runtime_binding
            if params.get("model_selection") is not None:
                reconcile_kwargs["model_selection"] = params["model_selection"]
            if "moa_enabled" in params:
                reconcile_kwargs["moa_enabled"] = params["moa_enabled"]
            moa_access = getattr(adapter, "moa_access_kwargs", None)
            if callable(moa_access):
                reconcile_kwargs.update(moa_access(request))
            reconcile_kwargs["execution_request"] = request
            try:
                await self.reconcile_session_mcp(
                    request.session_id,
                    compute_chat_send_mcp_needed(params),
                    **reconcile_kwargs,
                )
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except Exception:
                _schedule_feedback_once("error")
                raise

            # cloud memory: before chat hook
            plugin_owns_memory = memory_plugin_owns_session(request.params or {})
            if memory_mode == "cloud" and not plugin_owns_memory:
                mem_ctx = MemoryHookContext(
                    session_id=request.session_id or "default",
                    request_id=request.request_id or "",
                    channel_id=request.channel_id,
                    agent_name="main_agent",
                    workspace_dir=str(get_agent_home_dir()),
                    extra=request.params,
                )
                try:
                    await ExtensionRegistry.get_instance().trigger(AgentServerHookEvents.MEMORY_BEFORE_CHAT, mem_ctx)
                except asyncio.CancelledError:
                    _schedule_feedback_once("cancelled")
                    raise
                except Exception:
                    _schedule_feedback_once("error")
                    raise
                memory_block = "\n\n".join(b for b in mem_ctx.memory_blocks if b)
                inputs["memory_block"] = memory_block

            async def run_agent_task():
                return await adapter.process_message_impl(request, inputs)

            try:
                if schedule_session:
                    result = await self._session_manager.submit_and_wait(
                        session_id, run_agent_task
                    )
                else:
                    result = await run_agent_task()
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except Exception:
                _schedule_feedback_once("error")
                raise

            waiting_for_user = (
                result.payload.get("event_type") in USER_INTERACTION_EVENTS
                or any(chunk.get("event_type") in USER_INTERACTION_EVENTS
                       for chunk in result.payload.get("approval_chunks", []) if isinstance(chunk, dict))
            )
            if result.ok and result.payload.get("content"):
                content = result.payload["content"]
                content_str = content if isinstance(content, str) else str(content)
                repair_call = getattr(adapter, "repair_model_response", None)
                retry_without_a2ui_call = self._make_retry_without_a2ui_call(
                    adapter=adapter,
                    request=request,
                )
                try:
                    content_str = await finalize_assistant_response_if_a2ui(
                        content_str,
                        channel=request.channel_id,
                        user_query=user_turn.text,
                        request_id=request.request_id or "",
                        repair_call=repair_call,
                        retry_without_a2ui_call=retry_without_a2ui_call,
                    )
                except asyncio.CancelledError:
                    _schedule_feedback_once("cancelled")
                    raise
                except Exception:
                    _schedule_feedback_once("error")
                    raise
                if isinstance(content, str):
                    result.payload["content"] = content_str
                result.payload = _with_web_agent_template_payload(
                    result.payload,
                    request.params,
                    request.channel_id,
                    event_type="chat.final",
                )
                await _run_history_io(
                    append_history_record,
                    session_id=session_id,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    role="assistant",
                    event_type="chat.final",
                    content=content_str,
                    timestamp=time.time(),
                    extra=_with_heartbeat_history_metadata(
                        _with_web_agent_template_metadata(
                            None,
                            request.params,
                            request.channel_id,
                            event_type="chat.final",
                            payload=result.payload,
                        ),
                        request.params,
                    ),
                    mode=request.params.get("mode", "unknown"),
                )
                _schedule_feedback_once("success")

                # cloud memory: after chat hook
                if memory_mode == "cloud" and not plugin_owns_memory:
                    after_ctx = MemoryHookContext(
                        session_id=request.session_id or "default",
                        request_id=request.request_id or "",
                        channel_id=request.channel_id,
                        agent_name="main_agent",
                        workspace_dir=str(get_agent_home_dir()),
                        assistant_message=content_str,
                        extra=request.params,
                    )
                    await ExtensionRegistry.get_instance().trigger(AgentServerHookEvents.MEMORY_AFTER_CHAT, after_ctx)

                # auto memory: extract memories after conversation ends
                # 需要 auto_memory_enabled 和 memory.enabled 都为 true 才触发
                mode = request.params.get("mode", "code") if isinstance(request.params, dict) else "code"
                config = get_config()
                if not plugin_owns_memory and is_auto_memory_enabled(mode, config) and is_memory_enabled(mode, config):
                    _trigger_auto_memory_extraction(adapter, request, session_id, is_stream=False)

            if not feedback_scheduled:
                _schedule_feedback_once("success" if result.ok else "error")
            if completion_receipt is not None:
                await _await_history_receipt(completion_receipt)
            return result
        except Exception as exc:
            from jiuwenswarm.enterprise.capabilities.workspace.quota import (
                WorkspaceQuotaExceeded,
            )

            if isinstance(exc, WorkspaceQuotaExceeded):
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload=_workspace_quota_exceeded_payload(),
                    metadata=request.metadata,
                )
            raise

    async def deliver_session_input(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """Submit new text to this Session, independently of question answers."""
        from jiuwenswarm.runtime.session_input import (
            resolve_session_input_mode,
            validate_session_input,
        )

        input_mode = resolve_session_input_mode(request.params)
        if is_interrupt_resume_payload(request.params) or input_mode is None:
            raise ValueError("supplemental input requires an explicit input mode")
        validate_session_input(request.params)
        adapter = self._adapter
        deliver = getattr(adapter, "deliver_session_input_impl", None)
        if not callable(deliver):
            raise RuntimeError("active agent does not support supplemental input")
        session_id = self._session_manager.get_session_id(request.session_id)
        restore_chat_send_equipment_params(session_id, request.params)
        inputs, _memory_mode, _user_turn = await self._build_inputs_async(request)
        history_persisted = False
        async with aclosing(deliver(request, inputs)) as stream:
            async for chunk in stream:
                payload = chunk.payload if isinstance(chunk.payload, dict) else {}
                if not history_persisted and input_mode.value == "steer":
                    if (
                        payload.get("event_type") == "runtime.accepted"
                        and payload.get("input_boundary") != "stream"
                    ):
                        params = request.params if isinstance(request.params, dict) else {}
                        history_extra = _history_user_extra(params) or {}
                        history_extra.update({
                            "is_supplemental_input": True,
                            "supplemental_input": {
                                "execution_id": str(params.get("expected_execution_id") or ""),
                                "stream_offset": 0,
                            },
                        })
                        query = params.get("query") or params.get("content") or ""
                        await _run_history_io(
                            append_history_record,
                            session_id=session_id,
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            role="user",
                            content=_history_user_content(params, query),
                            timestamp=time.time(),
                            extra=history_extra,
                            channel_metadata=request.metadata,
                            mode=params.get("mode", "unknown"),
                        )
                        history_persisted = True
                yield chunk

    async def deliver_control_input(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """Inject an interaction answer into this Session's active execution."""
        if not is_interrupt_resume_payload(request.params):
            raise ValueError("control input must answer an active interaction")
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import bind_request_subject

        # 续聊不经过 process_message。这里绑定当次请求的名单，深研适配器里的 allows 才能放行已授权专家。
        # 不把 ContextVar token 留过 yield。关流可能发生在另一个 Task，跨上下文 reset 会抛 ValueError。
        stream = self._stream_control_input(request)
        try:
            while True:
                with bind_request_subject(request.metadata):
                    try:
                        chunk = await anext(stream)
                    except StopAsyncIteration:
                        return
                yield chunk
        finally:
            await stream.aclose()

    async def _stream_control_input(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
        session_id = self._session_manager.get_session_id(request.session_id)
        params = request.params if isinstance(request.params, dict) else {}
        restore_chat_send_equipment_params(session_id, params)
        inputs, _memory_mode, _user_turn = await self._build_inputs_async(request)
        await self.reconcile_session_mcp(
            request.session_id,
            compute_chat_send_mcp_needed(params),
            model_name=params.get("model_name"),
            history_before_request_id=request.request_id,
            execution_request=request,
            retain_moa_snapshot=True,
            **({"model_selection": params["model_selection"]} if params.get("model_selection") is not None else {}),
            **({"moa_enabled": params["moa_enabled"]} if "moa_enabled" in params else {}),
            **(adapter.moa_access_kwargs(request) if callable(getattr(adapter, "moa_access_kwargs", None)) else {}),
        )
        # 问题澄清答案 resume 走的是 control-input 路径（Runtime.session_work_kind 判定
        # 为 CONTROL_INPUT → _deliver_control → 本方法），**不经过** process_message_stream，
        # 所以 ask_user_answer 的落盘必须放在这里。否则刷新后 chat.ask_user_question 找不到
        # 配对的 chat.ask_user_answer，已答问题又会弹成实时交互框（卡在确认位置）。
        # request_id 必须用 params.request_id（原问题那一轮的 rid），而非本轮信封 id
        # （request.request_id 是前端为这次 resume 新生成的 req_xxx）——否则前端按
        # request_id 与 chat.ask_user_question 配对会失败。
        await _persist_ask_user_answer_history(request, session_id, params)
        # rid 用于 chunk 落盘的 request_id——用本轮信封 id（request.request_id），
        # 与 process_message_stream 一致：resume 这轮的 LLM 回复是新一轮产出，
        # 前端按信封 id 跟踪。chat.ask_user_answer 已上面用原问题 rid 单独落盘。
        rid = request.request_id
        cid = request.channel_id
        # chat.delta 累积器：对齐 process_message_stream 的 durable_pending_final_chunks
        # ——delta 增量不落盘，只累积文本；空 chat.final / 中断边界 / 流结束时合并成一条
        # chat.final 落盘。否则空 final 场景正文只在 delta 里，刷新后 delta 不在
        # _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES 被过滤、空 final 又被空壳规则丢弃，
        # 整段回复凭空消失。
        pending_final_chunks: list[str] = []
        # 首个非空 delta 到达时刻——对齐 pms 的 durable_pending_final_started_at，
        # 合并落盘时作 segment_started_at 传给 resolve_final_record_timestamp，
        # 使 chat.final 记录的 timestamp=气泡起始时刻、extra.completed_at=收尾时刻
        # （与 pms 路径时间语义一致）。
        # 单元素 list 持有首个非空 delta 时刻——list 可变，让 _persist_control_chunk_to_history
        # 能「读 + 重置」调用方闭包里的时刻（Python tuple 不可变，不能用 tuple）。
        pending_final_started_at_holder: list[float | None] = [None]
        # The answer resumes a turn the person drove: its successful end is followed by a
        # next-input suggestion, as a turn they sent is.
        from jiuwenswarm.agents.harness.common.recommendation import prompt_suggestion
        prompt_suggestion.forks.request_started(
            session_id, person_turn=_person_drove_turn(request, is_team_mode=False),
        )
        status = "success"
        waiting_for_user = False
        try:
            async with aclosing(adapter.process_message_stream_impl(request, inputs)) as stream:
                async for chunk in stream:
                    payload = chunk.payload if isinstance(getattr(chunk, "payload", None), dict) else {}
                    if payload.get("event_type") == "chat.error":
                        status = "error"
                    waiting_for_user = waiting_for_user or payload.get("event_type") in USER_INTERACTION_EVENTS
                    # 历史落盘：control-input 路径绕过了 process_message_stream 的落盘循环，
                    # 这里补上核心 event_type 的落盘，否则 resume 后 LLM 回复刷新后丢失。
                    try:
                        await self._persist_control_chunk_to_history(
                            chunk, request=request, session_id=session_id, rid=rid, cid=cid,
                            pending_final_chunks=pending_final_chunks,
                            pending_final_started_at_holder=pending_final_started_at_holder,
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "[JiuWenSwarm] deliver_control_input chunk 落盘失败: rid=%s", rid,
                        )
                    yield chunk
                # 流结束兜底：若仍有未落盘的 delta（不发 chat.final 的场景，如 Goal 中间态），
                # 补落一次——对齐 process_message_stream 收尾的 _persist_pending_final_text。
                if pending_final_chunks:
                    try:
                        await self._persist_pending_final_text_control(
                            request=request, session_id=session_id, rid=rid, cid=cid,
                            pending_final_chunks=pending_final_chunks,
                            segment_started_at=pending_final_started_at_holder[0],
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception(
                            "[JiuWenSwarm] deliver_control_input 流末 delta 兜底落盘失败: rid=%s", rid,
                        )
        except (asyncio.CancelledError, GeneratorExit):
            status = "cancelled"
            raise
        except Exception:
            status = "error"
            raise
        finally:
            # The resumed turn ends on a completion row of its own, after the answer written
            # under the question's request; the gateway reads it as the latest completed request.
            completion = (
                None if _session_message_owns_completion(request)
                else _complete_history_request(session_id, rid, terminal_status=status)
            )
            prompt_suggestion.forks.turn_ended(
                session_id, rid, status=status, waiting_for_user=waiting_for_user, completion=completion,
            )

    async def _persist_control_chunk_to_history(
        self,
        chunk: Any,
        *,
        request: AgentRequest,
        session_id: str,
        rid: str,
        cid: str,
        pending_final_chunks: list[str],
        pending_final_started_at_holder: list[float | None],
    ) -> None:
        """control-input 路径的 chunk 历史落盘（简化自 process_message_stream）。

        process_message_stream 有完整的 a2ui / durable / dedup 落盘机制（~700 行），
        control-input 路径不需要那些——resume 是简单 continuation，只需把核心
        event_type 的 chunk 落盘即可。这样刷新后 LLM 回复（chat.final）、思考
        （chat.reasoning）、工具调用（chat.tool_call）、用量（context.usage /
        chat.usage_summary）、再次提问（chat.ask_user_question）都能回显。

        chat.delta 增量与 process_message_stream 一致**不直接落盘**——只把文本
        累积到 pending_final_chunks；遇到非空 chat.final 落盘正文并清空累积器，
        遇到空 chat.final / chat.tool_call / chat.ask_user_question 边界时把累积的
        delta 合并落盘成一条 chat.final（由调用方在流末再兜底一次）。否则空 final
        场景正文只在 delta 里，刷新后整段回复凭空消失（#与 pms 同源问题）。

        pending_final_started_at_holder 是单元素 list，持有首个非空 delta 到达时刻，
        合并落盘时作 segment_started_at 传给 resolve_final_record_timestamp，使
        chat.final 记录 timestamp=气泡起始时刻、completed_at=收尾时刻（对齐 pms）。
        用 list 容器是为了让本方法能「读 + 重置」调用方闭包里的时刻（Python tuple
        不可变，故用 list）。
        """
        payload = getattr(chunk, "payload", None)
        if not isinstance(payload, dict):
            return
        et = payload.get("event_type")
        if not isinstance(et, str) or not et:
            return
        # should_record 判定（与 process_message_stream 一致）：
        # chat.* 或 context.usage 落盘；其余不落盘。
        should_record = (
                                et.startswith("chat.") and et != "chat.moa_status"
                            ) or et == "context.usage"
        if not should_record or skips_process_history(et):
            return
        # chat.delta / chat.reasoning 增量不落盘（与 process_message_stream 一致）。
        # chat.delta 文本累积到 pending_final_chunks，供空 final / 边界合并落盘。
        if et == "chat.delta":
            content = str(payload.get("content") or "")
            if content:
                if pending_final_started_at_holder[0] is None:
                    pending_final_started_at_holder[0] = time.time()
                pending_final_chunks.append(content)
            return
        if et == "chat.reasoning":
            return
        # 合并落盘累积 delta 时用的 segment_started_at（首个 delta 时刻），
        # 取出并重置 holder——对齐 pms _reset_durable_pending_final。
        segment_started_at = pending_final_started_at_holder[0]
        # 非空 chat.final 落盘时用的气泡起始时刻——pms line 4092 在 reset 前
        # 捕获 final_segment_started_at，使 final 记录 timestamp=起始时刻、
        # completed_at=收尾时刻。这里同样在重置 holder 前捕获。
        final_segment_started_at: float | None = None
        # 中断边界（tool_call / ask_user_question）：先把累积的 delta 合并落盘，
        # 否则中断前的正文没人收尾——对齐 pms line 3958-3966 的 _persist_pending_final_text。
        if et in ("chat.tool_call", "chat.ask_user_question"):
            if pending_final_chunks:
                await self._persist_pending_final_text_control(
                    request=request, session_id=session_id, rid=rid, cid=cid,
                    pending_final_chunks=pending_final_chunks,
                    segment_started_at=segment_started_at,
                )
                pending_final_started_at_holder[0] = None
        # chat.final：非空正文直接落盘并清空累积器（正文已由 final 承载）；
        # 空 final（仅收尾信号）则把累积的 delta 合并落盘——对齐 pms line 3989-3995。
        if et == "chat.final":
            final_content = str(payload.get("content") or "")
            if final_content:
                # 先捕获起始时刻再重置——pms line 4092-4094 同序。
                final_segment_started_at = pending_final_started_at_holder[0]
                pending_final_chunks.clear()
                pending_final_started_at_holder[0] = None
            elif pending_final_chunks:
                await self._persist_pending_final_text_control(
                    request=request, session_id=session_id, rid=rid, cid=cid,
                    pending_final_chunks=pending_final_chunks,
                    segment_started_at=segment_started_at,
                )
                pending_final_started_at_holder[0] = None
                return
        extra_fields = {k: v for k, v in payload.items() if k not in ("event_type", "content")}
        if not isinstance(extra_fields, dict):
            extra_fields = {}
        extra_fields = with_cross_session_history_metadata(
            _with_heartbeat_history_metadata(
                _with_web_agent_template_metadata(
                    extra_fields,
                    request.params,
                    cid,
                    event_type=et,
                    payload=payload,
                ),
                request.params,
            ),
            _cross_session_marker_from_params(request.params),
        ) or {}
        # chat.final 用气泡起始时刻（对齐 pms line 4142 传 final_segment_started_at）；
        # 其余事件传 None（resolve_final_record_timestamp 对非 final 事件忽略此参数）。
        record_segment_started_at = final_segment_started_at if et == "chat.final" else None
        record_timestamp = resolve_final_record_timestamp(
            event_type=et,
            segment_started_at=record_segment_started_at,
            extra_fields=extra_fields,
        )
        await _run_history_io(
            append_history_record,
            session_id=session_id,
            request_id=rid,
            channel_id=cid,
            role="assistant",
            event_type=et,
            content=payload.get("content") or payload.get("error") or "",
            timestamp=record_timestamp,
            extra=extra_fields if extra_fields else None,
            mode=request.params.get("mode", "unknown") if isinstance(request.params, dict) else "unknown",
        )

    async def _persist_pending_final_text_control(
        self,
        *,
        request: AgentRequest,
        session_id: str,
        rid: str,
        cid: str,
        pending_final_chunks: list[str],
        segment_started_at: float | None,
    ) -> None:
        """把累积的 chat.delta 文本合并成一条 chat.final 落盘（control-input 路径）。

        对齐 process_message_stream 的 _persist_pending_final_text：delta 增量不落盘，
        只累积；空 chat.final / 中断边界 / 流结束时调本方法把累积文本合并落盘。否则
        空 final 场景正文只在 delta 里，刷新后 delta 被过滤、空 final 被空壳规则丢弃，
        整段回复凭空消失。

        segment_started_at 为首个非空 delta 到达时刻，传给 resolve_final_record_timestamp
        使记录 timestamp=气泡起始时刻、extra.completed_at=收尾时刻（对齐 pms）。

        注意：不透传 request.params 里的 source/proactive_* 字段——control-input 路径
        的 params 是 resume 信封参数（带 source=ask_user_interrupt），这些是中断答案的
        语义标签，不应泄到 LLM 回复气泡的 chat.final 记录里（pms 的透传面向的是
        proactive_recommendation 等正常 chat_send 来源，control 路径语义不同）。
        """
        if not pending_final_chunks:
            return
        pending_text = "".join(pending_final_chunks)
        pending_final_chunks.clear()
        if not pending_text:
            return
        extra_fields: dict[str, Any] = {}
        extra_fields = with_cross_session_history_metadata(
            _with_heartbeat_history_metadata(
                _with_web_agent_template_metadata(
                    extra_fields,
                    request.params,
                    cid,
                    event_type="chat.final",
                ),
                request.params,
            ),
            _cross_session_marker_from_params(request.params),
        ) or {}
        record_timestamp = resolve_final_record_timestamp(
            event_type="chat.final",
            segment_started_at=segment_started_at,
            extra_fields=extra_fields,
        )
        await _run_history_io(
            append_history_record,
            session_id=session_id,
            request_id=rid,
            channel_id=cid,
            role="assistant",
            event_type="chat.final",
            content=pending_text,
            timestamp=record_timestamp,
            extra=extra_fields if extra_fields else None,
            mode=request.params.get("mode", "unknown") if isinstance(request.params, dict) else "unknown",
        )

    @history_context_stream
    async def process_message_stream(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """处理流式请求，并带上本次请求的用户身份。"""
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import bind_request_subject
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_preferred_language_memo,
            current_preferred_language_user_id,
            framework_language_from_params,
        )

        from jiuwenswarm.common.config import TurnConfigSnapshot

        # Keep language prefetch in the first input snapshot. No ContextVar
        # token may survive a yield since a different task can close us.
        framework_lang = None
        preferred_user_id = None
        snapshot = TurnConfigSnapshot.for_stream()
        stream = self._process_message_stream(request)
        try:
            while True:
                with bind_request_subject(request.metadata), snapshot.bind():
                    if framework_lang is None:
                        async with bind_preferred_language(request) as preferred_lang:
                            preferred_user_id = current_preferred_language_user_id()
                            framework_lang = framework_language_from_params(request.params, preferred_lang)
                    with bind_preferred_language_memo(
                        user_id=preferred_user_id,
                        language=framework_lang,
                    ):
                        try:
                            chunk = await anext(stream)
                        except StopAsyncIteration:
                            return
                yield chunk
        finally:
            snapshot.close()
            await stream.aclose()

    async def _process_message_stream(
            self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """处理流式请求.

        支持多 session 并发执行，同 session 内任务按先进后出顺序执行.
        """
        admitted_at = time.perf_counter()
        # Streaming command.goal: get/pause/clear stay one-shot; set/resume
        # continue into the DeepAdapter attach→set/resume→read path below.
        if request.req_method == ReqMethod.COMMAND_GOAL:
            params = request.params if isinstance(request.params, dict) else {}
            action = str(params.get("action", "get") or "get").strip().lower()
            if action not in {"set", "resume"}:
                try:
                    adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
                    session_id = self._session_manager.get_session_id(request.session_id)
                    goal_result = await adapter.handle_goal_command_structured(params, session_id)
                    if goal_result is None:
                        yield AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            payload={"event_type": "chat.error", "error": "Goal command not handled"},
                            is_complete=True,
                        )
                        return
                    result_type = goal_result.get("result_type")
                    if result_type == "goal_error":
                        yield AgentResponseChunk(
                            request_id=request.request_id,
                            channel_id=request.channel_id,
                            payload={
                                "event_type": "chat.error",
                                "code": goal_result.get("error_code", "goal_error"),
                                "error": goal_result.get("error", "goal operation failed"),
                                "goal": goal_result.get("goal"),
                            },
                            is_complete=True,
                        )
                        return
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={
                            "event_type": "goal.snapshot",
                            "action": goal_result.get("action", action),
                            "goal": goal_result.get("goal"),
                            "cleared_goal": goal_result.get("cleared_goal"),
                            "message": goal_result.get("output", ""),
                        },
                        is_complete=True,
                    )
                except Exception as exc:
                    logger.exception(
                        "[JiuWenSwarm] streaming COMMAND_GOAL failed: request_id=%s error=%s",
                        request.request_id,
                        exc,
                    )
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload={"event_type": "chat.error", "error": f"Goal command error: {exc}"},
                        is_complete=True,
                    )
                return
            # set/resume: fall through to streaming adapter (no user-history write).

        # SkillDev 流式请求：直接委托给 SkillDevService，绕过 ReActAgent
        if request.req_method in _SKILLDEV_METHODS:
            service = self._get_skilldev_service()
            try:
                async for chunk in service.handle(request):
                    yield chunk
            except Exception as exc:
                logger.error("[JiuWenSwarm] skilldev 流式请求处理失败: %s", exc)
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={"event_type": "skilldev.error", "error": str(exc)},
                    is_complete=True,
            )
            return

        # 无状态 RPC（skills / plugins / Skill Graph）不需要 adapter，
        # 委托给非流式 handler 并包装为单个 chunk，避免触发 adapter 懒初始化。
        # skilldev 已由上面的流式分支处理，这里不会再命中。
        for stateless_handler in (
            self._handle_skills_request,
            self._handle_plugins_request,
            self._handle_package_catalog_request,
        ):
            stateless_response = await stateless_handler(request)
            if stateless_response is not None:
                if stateless_response.ok:
                    chunk_payload = stateless_response.payload
                else:
                    # handler 内部捕获异常并以 ok=False 返回时，注入 chat.error
                    # 事件标记，使下游能识别为错误（与非流式 resp.ok 传播等价）。
                    raw_payload = stateless_response.payload
                    error_msg = (
                        raw_payload.get("error", "unknown error")
                        if isinstance(raw_payload, dict)
                        else "unknown error"
                    )
                    chunk_payload = {"event_type": "chat.error", "error": error_msg}
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload=chunk_payload,
                    is_complete=True,
                )
                return

        adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
        validator = getattr(adapter, "validate_auto_permission_workspace_request", None)
        if callable(validator):
            validator(request)

        session_id = self._session_manager.get_session_id(request.session_id)
        if isinstance(request.params, dict):
            restore_chat_send_equipment_params(session_id, request.params)
        query = request.params.get("query", "")

        mode = request.params.get("mode", "") if isinstance(request.params, dict) else ""
        team_flag = request.params.get("team", False) if isinstance(request.params, dict) else False
        is_team_mode = team_flag or is_team_runtime_mode(mode)
        from jiuwenswarm.agents.harness.common.recommendation import prompt_suggestion
        prompt_suggestion.forks.request_started(
            session_id, person_turn=_person_drove_turn(request, is_team_mode=is_team_mode),
        )
        # proactive_recommendation 是系统触发的推荐指令（不是用户说的话），不写 user
        # history——否则刷新页面会显示"[主动推荐指令] xxx"这种用户没说过的消息。
        # command.goal set history is written only after a successful set inside
        # the DeepAdapter stream path (same success gate as unary process_message).
        params_for_history = request.params if isinstance(request.params, dict) else {}
        history_channel_metadata = (
            dict(request.metadata)
            if isinstance(request.metadata, dict)
            else None
        )
        if history_channel_metadata is not None:
            history_channel_metadata.pop(
                TEAM_EXECUTION_CONTEXT_METADATA_KEY,
                None,
            )

        rid = request.request_id
        cid = request.channel_id
        feedback_scheduled = _session_message_owns_completion(request)
        completion_receipt = None
        # The turn stopped on a question to the user (ask_user, confirmation, permission, evolution approval).
        waiting_for_user = False

        def _schedule_feedback_once(terminal_status: str) -> None:
            nonlocal feedback_scheduled, completion_receipt
            if feedback_scheduled:
                return
            completion_receipt = _complete_history_request(
                session_id,
                rid,
                terminal_status=terminal_status,
            )
            feedback_scheduled = True
            prompt_suggestion.forks.turn_ended(
                session_id, rid, status=terminal_status, waiting_for_user=waiting_for_user,
                completion=completion_receipt,
            )

        # 配额身份由 bind_request_tenant 信封覆盖整轮请求，此处只刷新策略缓存。
        history_started_at = time.perf_counter()
        normal_eval = (
            is_eval_mode() and is_normal_mode(params_for_history.get("mode"))
            and request.req_method == ReqMethod.CHAT_SEND and request.channel_id != "web"
        )
        prepared_inputs = None
        await _reload_workspace_quota_policies_if_enabled()
        if (
            request.req_method != ReqMethod.COMMAND_GOAL
            and _should_record_user_history(params_for_history)
        ):
            # Reject before history recording: a rejected message must not be
            # restored into the model context on the next session warmup.
            try:
                try:
                    await _check_user_input_guard(adapter, request, query)
                except InputTooLongError:
                    _schedule_feedback_once("error")
                    raise
                write = _run_history_io(
                    append_history_record,
                    session_id=session_id,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    role="user",
                    content=_history_user_content(params_for_history, query),
                    timestamp=time.time(),
                    extra=_history_user_extra(params_for_history),
                    channel_metadata=history_channel_metadata,
                    mode=params_for_history.get("mode", "unknown"),
                )
                workspace_override = params_for_history.get("workspace_dir")
                if normal_eval and not (
                    params_for_history.get("answers")
                    or (isinstance(workspace_override, str) and workspace_override.strip())
                ):
                    # Normal's input builder does not run prompt.context. With
                    # no directory override it can read ahead while the user
                    # record commits. A rejected write still wins over an
                    # input preparation error and prevents model execution.
                    written, prepared_inputs = await asyncio.gather(
                        write, self._build_inputs_async(request), return_exceptions=True,
                    )
                    if isinstance(written, BaseException):
                        raise written
                else:
                    await write
            except Exception as exc:
                from jiuwenswarm.enterprise.capabilities.workspace.quota import (
                    WorkspaceQuotaExceeded,
                )

                if isinstance(exc, WorkspaceQuotaExceeded):
                    yield AgentResponseChunk(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        payload=_workspace_quota_exceeded_payload(stream=True),
                        is_complete=True,
                    )
                    return
                raise
        inputs_started_at = time.perf_counter()
        logger.info(
            "[JiuWenSwarm] 处理流式请求: request_id=%s channel_id=%s session_id=%s sdk=%s",
            request.request_id, request.channel_id, session_id, self._sdk_name,
        )

        try:
            if isinstance(prepared_inputs, BaseException):
                raise prepared_inputs
            if prepared_inputs is None:
                prepared_inputs = await self._build_inputs_async(request)
            inputs, memory_mode, user_turn = prepared_inputs
            logger.debug(
                "Chat input preparation request_id=%s setup_ms=%.2f guarded_history_ms=%.2f inputs_ms=%.2f",
                rid, (history_started_at - admitted_at) * 1000,
                (inputs_started_at - history_started_at) * 1000,
                (time.perf_counter() - inputs_started_at) * 1000,
            )
        except asyncio.CancelledError:
            _schedule_feedback_once("cancelled")
            raise
        except _TeamPlanApprovalPayloadError as exc:
            _schedule_feedback_once("error")
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload={"event_type": "chat.error", "error": str(exc)},
                is_complete=False,
            )
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload=None,
                is_complete=True,
            )
            return
        except Exception:
            _schedule_feedback_once("error")
            raise

        # Session-level MCP enable: reconcile to explicit mcp ∪ equipment
        # connectors before the agent runs. Always pass a list (never None):
        # empty clears selection when neither side contributes names.
        params = request.params if isinstance(request.params, dict) else {}
        try:
            runtime_binding = await self._resolve_runtime_binding_for_request(
                adapter,
                request,
                session_id,
            )
        except (OSError, TypeError, ValueError) as exc:
            yield AgentResponseChunk(
                request_id=rid,
                channel_id=cid,
                payload={"event_type": "chat.error", "error": str(exc)},
                is_complete=True,
            )
            return
        reconcile_kwargs: dict[str, Any] = {
            "model_name": params.get("model_name"),
            "history_before_request_id": request.request_id,
        }
        if runtime_binding is not None:
            reconcile_kwargs["runtime_binding"] = runtime_binding
        if params.get("model_selection") is not None:
            reconcile_kwargs["model_selection"] = params["model_selection"]
        if "moa_enabled" in params:
            reconcile_kwargs["moa_enabled"] = params["moa_enabled"]
        moa_access = getattr(adapter, "moa_access_kwargs", None)
        if callable(moa_access):
            reconcile_kwargs.update(moa_access(request))
        reconcile_kwargs["execution_request"] = request
        try:
            if not normal_eval or callable(getattr(adapter, "reconcile_session_mcp", None)):
                await self.reconcile_session_mcp(
                    request.session_id,
                    compute_chat_send_mcp_needed(params),
                    **reconcile_kwargs,
                )
            # Team 的交互回答走普通流式路径，不经过 deliver_control_input。
            # 与单 Agent 使用同一落盘格式，按原问题的 params.request_id 配对。
            await _persist_ask_user_answer_history(request, session_id, params)
        except asyncio.CancelledError:
            _schedule_feedback_once("cancelled")
            raise
        except RuntimeError as exc:
            _schedule_feedback_once("error")
            if not is_team_mode:
                raise
            async for chunk in _team_preflight_failure_chunks(rid, cid, session_id, exc):
                yield chunk
            return
        except Exception:
            _schedule_feedback_once("error")
            raise

        # Team 模式：把整个 turn 交给 team_helpers。它先用 turn.text（用户原
        # 文）解析 /debug、$member 与 slash，再用同一个 render() 投递，因此
        # leader 收到的信封与单 agent 逐字段一致。
        if is_team_mode:
            inputs[TEAM_USER_TURN_KEY] = user_turn
            logger.info(
                "[JiuWenSwarm] Team模式 user turn: text=%s",
                str(user_turn.text)[:100],
            )

        # cloud memory: before chat hook
        plugin_owns_memory = memory_plugin_owns_session(request.params or {})
        if memory_mode == "cloud" and not plugin_owns_memory:
            mem_ctx = MemoryHookContext(
                session_id=request.session_id or "default",
                request_id=request.request_id or "",
                channel_id=request.channel_id,
                agent_name="main_agent",
                workspace_dir=str(get_agent_home_dir()),
                extra=request.params,
            )
            try:
                await ExtensionRegistry.get_instance().trigger(AgentServerHookEvents.MEMORY_BEFORE_CHAT, mem_ctx)
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except Exception:
                _schedule_feedback_once("error")
                raise
            memory_block = "\n\n".join(b for b in mem_ctx.memory_blocks if b)
            inputs["memory_block"] = memory_block

        stream_queue = asyncio.Queue(maxsize=self.STREAM_QUEUE_MAXSIZE)
        stream_done = asyncio.Event()
        producer_cancellation: asyncio.CancelledError | None = None
        final_answer_content = ""
        final_answer_chunks: list[str] = []
        durable_pending_final_chunks: list[str] = []
        durable_pending_final_started_at: float | None = None
        durable_pending_team_segment_id: str | None = None
        durable_pending_reasoning_chunks: list[str] = []
        # reasoning 首/末帧时刻（epoch ms）：随 reasoning_content 一起落盘，供刷新后
        # 恢复耗时终点；即使 final/closeReasoning 丢失，末帧也是真实事件时刻。
        durable_pending_reasoning_started_at: float | None = None
        durable_pending_reasoning_updated_at: float | None = None
        durable_final_content = ""
        output_phase_metadata: dict[str, Any] = {}
        durable_pending_final_order: dict[str, Any] | None = None
        durable_pending_reasoning_order: dict[str, Any] | None = None
        # Team 成员的 delta/reasoning 与 leader 交错到达，各自分桶，只被成员自己的
        # 边界冲刷，避免成员正文被记成 leader 消息、reasoning 错配（见模块说明）。
        team_member_history = TeamMemberStreamHistory()
        # 这条流是否带过 Goal 事件。Goal 仍 active 时流结束是不发 chat.final 的
        # （见 interface_deep._should_emit_stream_end_chat_final），气泡里的正文
        # 就没人落盘；收尾时按这个标记补一次，只影响 Goal 流。
        saw_goal_stream_output = False
        # Latest explicit Goal state observed on this stream. This is deliberately
        # tri-state: absence/malformed state must never be guessed as terminal.
        goal_stream_terminal_observed: bool | None = None
        # The physical request id can outlive more than one logical Goal command:
        # a later set/resume may reuse this stream's output lease. Track the
        # logical identity from Goal events instead of equating it with ``rid``.
        goal_stream_goal_id: str | None = None
        goal_stream_goal_revision: int | None = None
        goal_stream_terminal_goal: dict[str, Any] | None = None
        # Keep the concrete child alive through façade settlement. The root
        # DeepAdapter may evict a very long-running (> idle TTL) child as soon
        # as its generator returns, before this outer stream emits its tail.
        goal_stream_state_adapter: Any | None = None

        def _note_durable_reasoning_delta(payload: dict[str, Any]) -> None:
            nonlocal durable_pending_reasoning_started_at, durable_pending_reasoning_updated_at
            nonlocal durable_pending_reasoning_order
            if durable_pending_reasoning_started_at is None:
                durable_pending_reasoning_order = payload.get("output_order")
            now_ms = time.time() * 1000
            if durable_pending_reasoning_started_at is None:
                durable_pending_reasoning_started_at = now_ms
            durable_pending_reasoning_updated_at = now_ms

        def _consume_durable_reasoning_content() -> tuple[str, float | None, float | None]:
            nonlocal \
                durable_pending_reasoning_chunks, \
                durable_pending_reasoning_started_at, \
                durable_pending_reasoning_updated_at
            reasoning_text = "".join(durable_pending_reasoning_chunks)
            started_at = durable_pending_reasoning_started_at
            updated_at = durable_pending_reasoning_updated_at
            durable_pending_reasoning_chunks = []
            durable_pending_reasoning_started_at = None
            durable_pending_reasoning_updated_at = None
            return reasoning_text, started_at, updated_at

        def _attach_reasoning_content(extra_fields: dict[str, Any] | None = None) -> dict[str, Any] | None:
            reasoning_text, started_at, updated_at = _consume_durable_reasoning_content()
            if not reasoning_text.strip():
                return extra_fields
            merged = dict(extra_fields) if isinstance(extra_fields, dict) else {}
            merged["reasoning_content"] = reasoning_text
            if durable_pending_reasoning_order:
                merged["reasoning_output_order"] = durable_pending_reasoning_order
            merged["reasoning_updated_at"] = updated_at or started_at or (time.time() * 1000)
            return merged

        async def _persist_pending_reasoning(member_key: str | None = None) -> None:
            """Persist reasoning left unattached at an interaction or stream boundary."""
            now_ms = time.time() * 1000
            if member_key is not None:
                pending = team_member_history.take_pending_reasoning(member_key)
                if pending is None:
                    return
                started_at, extra_fields = pending
            else:
                reasoning_text, started_at, updated_at = _consume_durable_reasoning_content()
                if not reasoning_text.strip():
                    return
                extra_fields = {
                    **output_phase_metadata,
                    "reasoning_output_order": durable_pending_reasoning_order,
                    "reasoning_content": reasoning_text,
                    "reasoning_updated_at": updated_at or started_at or now_ms,
                }
            await _run_history_io(
                append_history_record,
                session_id=session_id,
                request_id=rid,
                channel_id=cid,
                role="assistant",
                event_type="chat.reasoning",
                content="",
                timestamp=(started_at or now_ms) / 1000,
                extra=_with_web_agent_template_metadata(
                    extra_fields,
                    request.params,
                    cid,
                    event_type="chat.reasoning",
                ),
                mode=request.params.get("mode", "unknown"),
            )

        def _reset_durable_pending_final() -> None:
            nonlocal durable_pending_final_chunks, durable_pending_final_started_at, durable_pending_final_order
            nonlocal durable_pending_team_segment_id
            durable_pending_final_order = None
            durable_pending_final_chunks = []
            durable_pending_final_started_at = None
            durable_pending_team_segment_id = None

        def _note_durable_pending_final_delta(content: str, payload: dict[str, Any]) -> None:
            nonlocal durable_pending_final_started_at, durable_pending_final_order
            nonlocal durable_pending_team_segment_id
            if durable_pending_final_started_at is None:
                durable_pending_final_started_at = time.time()
                durable_pending_final_order = payload.get("output_order")
                durable_pending_team_segment_id = payload.get("team_output_segment_id")
            durable_pending_final_chunks.append(content)

        def _note_goal_stream_payload(event_type: str, payload: dict[str, Any]) -> None:
            nonlocal saw_goal_stream_output, goal_stream_terminal_observed
            nonlocal goal_stream_state_adapter
            nonlocal goal_stream_goal_id, goal_stream_goal_revision
            nonlocal goal_stream_terminal_goal
            if event_type.startswith("goal.") or payload.get("goal_intermediate"):
                saw_goal_stream_output = True
            event_goal_id, event_goal_revision = _goal_stream_identity(payload)
            if event_goal_id:
                goal_stream_goal_id = event_goal_id
                goal_stream_goal_revision = event_goal_revision
            terminal_state = _goal_stream_terminal_state(event_type, payload)
            if terminal_state is not None:
                # A later declaration on this stream supersedes an older one.
                # The live Goal record is checked again at the send boundary to
                # cover a replacement/resume performed by another request.
                goal_stream_terminal_observed = terminal_state
                if terminal_state is True:
                    goal_payload = payload.get("goal")
                    goal_stream_terminal_goal = (
                        dict(goal_payload) if isinstance(goal_payload, dict) else None
                    )
                current_adapter = _goal_stream_session_adapter(adapter, session_id)
                if current_adapter is not None:
                    goal_stream_state_adapter = current_adapter

        async def _persist_pending_final_text(*, completed_at: float | None = None) -> None:
            nonlocal durable_final_content
            pending_text = "".join(durable_pending_final_chunks)
            segment_started_at = durable_pending_final_started_at
            segment_order = durable_pending_final_order
            segment_id = durable_pending_team_segment_id
            _reset_durable_pending_final()
            if not pending_text or (not segment_id and pending_text == durable_final_content):
                return
            extra_fields = _attach_reasoning_content({
                **output_phase_metadata,
                **({"output_order": segment_order} if segment_order else {}),
                **({"team_output_segment_id": segment_id} if segment_id else {}),
                **({"completed_at": completed_at} if completed_at is not None else {}),
                **{
                    k: v for k, v in request.params.items()
                    if k in ("source", "proactive_type", "proactive_target", "automation", "proactive_rec_id")
                },
            })
            if not isinstance(extra_fields, dict):
                extra_fields = {}
            extra_fields = with_cross_session_history_metadata(
                _with_heartbeat_history_metadata(
                    _with_web_agent_template_metadata(
                        extra_fields,
                        request.params,
                        cid,
                        event_type="chat.final",
                    ),
                    request.params,
                ),
                _cross_session_marker_from_params(request.params),
            ) or {}
            record_timestamp = resolve_final_record_timestamp(
                event_type="chat.final",
                segment_started_at=segment_started_at,
                extra_fields=extra_fields,
            )
            await _run_history_io(
                append_history_record,
                session_id=session_id,
                request_id=rid,
                channel_id=cid,
                role="assistant",
                event_type="chat.final",
                content=pending_text,
                timestamp=record_timestamp,
                # 透传 proactive 标记到 history——刷新页面时前端靠 payload.source===
                # 'proactive_recommendation' 渲染推荐卡片，不带则退化白色气泡。
                extra=extra_fields if extra_fields else None,
                mode=request.params.get("mode", "unknown"),
            )
            durable_final_content = pending_text

        async def _persist_team_member_pending_final(
            member_key: str | None = None,
            *,
            completed_at: float | None = None,
        ) -> None:
            if member_key is None:
                pending_items = team_member_history.take_all_pending_finals(completed_at=completed_at)
            else:
                item = team_member_history.take_pending_final(member_key, completed_at=completed_at)
                pending_items = [item] if item is not None else []
            for item in pending_items:
                extra_fields = dict(item.extra)
                record_timestamp = resolve_final_record_timestamp(
                    event_type="chat.final",
                    segment_started_at=item.started_at,
                    extra_fields=extra_fields,
                )
                await _run_history_io(
                    append_history_record,
                    session_id=session_id,
                    request_id=rid,
                    channel_id=cid,
                    role="assistant",
                    event_type="chat.final",
                    content=item.content,
                    timestamp=record_timestamp,
                    extra=extra_fields,
                    mode=request.params.get("mode", "unknown"),
                )

        async def _note_team_member_stream_event(
            member_key: str,
            event_type: str,
            payload: dict[str, Any],
            content: str,
        ) -> bool:
            """Buffer/flush a teammate frame in its own bucket; return whether to record it."""
            if event_type == "chat.delta":
                team_member_history.note_delta(member_key, content, payload)
                return False
            if event_type == "chat.reasoning":
                team_member_history.note_reasoning(member_key, content, payload)
                return False
            if event_type in MEMBER_SEGMENT_BOUNDARY_EVENTS:
                await _persist_team_member_pending_final(member_key)
                if event_type in USER_INTERACTION_EVENTS:
                    await _persist_pending_reasoning(member_key)
            elif event_type == "chat.final":
                ensure_final_mode_inplace(payload)
                if content:
                    team_member_history.discard_text(member_key, final_content=content)
                else:
                    await _persist_team_member_pending_final(member_key)
            return True

        async def _persist_input_boundary(payload: dict[str, Any]) -> None:
            # Flush BEFORE writing the user. This is the same ordered boundary
            # the browser receives, so reload cannot merge old/new answers.
            await _persist_pending_final_text(completed_at=payload["timestamp"] / 1000)
            await _persist_pending_reasoning()
            await _persist_team_member_pending_final(completed_at=payload["timestamp"] / 1000)
            await _run_history_io(
                append_history_record,
                session_id=session_id,
                request_id=payload["input_request_id"],
                channel_id=cid,
                role="user",
                content=payload["content"],
                timestamp=payload["timestamp"] / 1000,
                extra={
                    **(_history_user_extra({"media_items": payload.get("media_items")}) or {}),
                    "output_order": payload.get("output_order"),
                    "is_supplemental_input": True,
                    **{
                        key: payload[key]
                        for key in ("message_origin", "session_message_id", "cross_session")
                        if key in payload
                    },
                },
                mode=request.params.get("mode", "unknown"),
            )

        async def run_stream_task():
            nonlocal producer_cancellation
            logger.info("[JiuWenSwarm] run_stream_task started: request_id=%s session_id=%s", rid, session_id)
            _put_count = 0
            producer_stream: AsyncIterator[AgentResponseChunk] | None = None
            try:
                producer_stream = adapter.process_message_stream_impl(request, inputs)
                async for chunk in producer_stream:
                    _put_count += 1
                    if _put_count <= 3:
                        _pl = getattr(chunk, "payload", None) or {}
                        _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""
                        logger.info(
                            "[JiuWenSwarm] run_stream_task chunk #%s: request_id=%s event_type=%s",
                            _put_count, rid, _et,
                        )
                    await stream_queue.put(("chunk", chunk))
            except asyncio.CancelledError as exc:
                producer_cancellation = exc
                logger.info("[JiuWenSwarm] 流式任务被取消: request_id=%s session_id=%s", rid, session_id)
                # The outer consumer owns cancellation and awaits this task in
                # its finally block.  Do not enqueue into a potentially full
                # bounded queue after that consumer has gone away.
                raise
            except Exception as exc:
                logger.exception("[JiuWenSwarm] 流式任务异常: %s", exc)
                try:
                    await stream_queue.put(("error", exc))
                except asyncio.CancelledError as cancel_exc:
                    producer_cancellation = cancel_exc
                    raise
            finally:
                try:
                    if producer_stream is not None:
                        close_stream = getattr(producer_stream, "aclose", None)
                        if callable(close_stream):
                            try:
                                await close_stream()
                            except asyncio.CancelledError as exc:
                                producer_cancellation = exc
                                raise
                            except Exception:
                                logger.debug(
                                    "[JiuWenSwarm] stream producer close failed: request_id=%s",
                                    rid,
                                    exc_info=True,
                                )
                finally:
                    logger.info(
                        "[JiuWenSwarm] run_stream_task finished: request_id=%s total_chunks=%s",
                        rid, _put_count,
                    )
                    stream_done.set()

        stream_task = asyncio.create_task(run_stream_task())

        suppress_a2ui_stream = False
        a2ui_pending_render_sent = False
        a2ui_stream_probe = ""
        team_a2ui_blocks = _a2ui_symbol("TeamA2UIBlockBuffer")() if is_team_mode else None
        repair_call = getattr(adapter, "repair_model_response", None)
        retry_without_a2ui_call = self._make_retry_without_a2ui_call(
            adapter=adapter,
            request=request,
        )

        team_a2ui_tasks: dict[tuple[str, str], asyncio.Task] = {}
        team_a2ui_pending_finals: dict[tuple[str, str], dict[str, Any]] = {}

        # proactive 请求：source 标记在 request.params 里，由外层 proactive_adapter
        # 消费流时注入到 chunk。这里（生产端）收不到注入后的 source，只能自己按同一
        # 规则判定"话术轮"：工具轮总结 final / 延续轮 final 不带 proactive 标记落盘，
        # 只有最后一个非工具轮非空 final（=推荐话术）落盘带 source/rec_id——否则刷新
        # 后 history 里每一条 chat.final 都带 rec_id，被渲染成多张推荐卡片（bug）。
        # "最后一个"要等流结束才能确定，故缓存话术轮候选、流末补落。
        # Proactive recommendation engine removed; never inject recommendation cards.
        is_proactive_request = False
        proactive_pending_final: dict[str, Any] | None = None
        # 自上一个 chat.final 以来是否出现过 chat.tool_call（用于识别工具轮总结 final）。
        saw_proactive_tool_call_since_final = False

        async def _persist_proactive_final_record(
            *,
            content: str,
            payload: dict[str, Any],
            marked: bool,
        ) -> None:
            """落盘 proactive 流的一条 chat.final 记录。

            marked=True（话术轮/最后一个非工具轮非空 final）时带
            source/proactive_rec_id，刷新后前端渲染成推荐卡片；否则为普通
            气泡（工具轮总结、延续轮文本等不参与卡片渲染）。
            """
            extra_fields: dict[str, Any] = {
                k: v for k, v in payload.items()
                if k not in ("event_type", "event", "content")
            }
            if marked:
                # 只给话术轮补 proactive 标记（请求级参数仅这一条记录消费）。
                for pk in (
                    "source",
                    "proactive_type",
                    "proactive_target",
                    "automation",
                    "proactive_rec_id",
                ):
                    if pk not in extra_fields and pk in request.params:
                        extra_fields[pk] = request.params[pk]
            extra_fields = _attach_reasoning_content(extra_fields) or {}
            extra_fields = with_cross_session_history_metadata(
                _with_heartbeat_history_metadata(
                    _with_web_agent_template_metadata(
                        extra_fields,
                        request.params,
                        cid,
                        event_type="chat.final",
                    ),
                    request.params,
                ),
                _cross_session_marker_from_params(request.params),
            ) or {}
            await _run_history_io(
                append_history_record,
                session_id=session_id,
                request_id=rid,
                channel_id=cid,
                role="assistant",
                event_type="chat.final",
                content=content,
                timestamp=resolve_final_record_timestamp(
                    event_type="chat.final",
                    segment_started_at=None,
                    extra_fields=extra_fields,
                ),
                extra=extra_fields if extra_fields else None,
                mode=request.params.get("mode", "unknown"),
            )

        async def _finalize_team_a2ui_block(payload: dict[str, Any], decision: Any) -> None:
            try:
                finalized = await finalize_assistant_response_if_a2ui(
                    decision.raw_block,
                    channel=cid,
                    user_query=user_turn.text,
                    request_id=f"{rid}:{decision.key[0]}:{decision.key[1]}",
                    repair_call=repair_call,
                    retry_without_a2ui_call=retry_without_a2ui_call,
                )
            except Exception:  # noqa: BLE001
                logger.exception(
                    "Team A2UI local finalization failed: request_id=%s round=%s member=%s",
                    rid,
                    decision.key[0],
                    decision.key[1],
                )
                finalized = decision.raw_block
            await stream_queue.put((
                "team_a2ui_finalized",
                (payload, decision, finalized),
            ))

        def _schedule_team_a2ui_block(payload: dict[str, Any], decision: Any) -> None:
            logger.info(
                "Team A2UI block finalization scheduled: request_id=%s round=%s member=%s",
                rid,
                decision.key[0],
                decision.key[1],
            )
            team_a2ui_tasks[decision.key] = asyncio.create_task(
                _finalize_team_a2ui_block(payload, decision)
            )

        def _process_team_a2ui_payload(
                payload: dict[str, Any],
        ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
            """Schedule member-local finalization without pausing teammates."""
            if team_a2ui_blocks is None:
                return [], payload
            event_type = str(payload.get("event_type") or "")
            content = str(payload.get("content") or "")
            key = team_a2ui_blocks.key_for(payload)
            if event_type == "chat.final" and key in team_a2ui_tasks:
                team_a2ui_pending_finals[key] = payload
                return [], None

            decision = team_a2ui_blocks.consume(payload, event_type, content)
            if decision is None:
                return [], payload

            direct_payloads: list[dict[str, Any]] = []
            if decision.passthrough:
                direct_payloads.append({**payload, "content": decision.passthrough})

            if decision.replacement is not None:
                return direct_payloads, {**payload, "content": decision.replacement}

            if decision.raw_block:
                _schedule_team_a2ui_block(payload, decision)
            if decision.suppress:
                return direct_payloads, None
            return direct_payloads, payload

        _yielded_from_queue = 0
        logger.info(
            "[JiuWenSwarm] consumer loop starting: request_id=%s is_team=%s",
            rid, is_team_mode,
        )
        stream_aborted = False
        abort_terminal_status = "cancelled"
        completion_status = "success"
        terminal_final_persisted = False

        try:
            while (
                    not stream_done.is_set()
                    or not stream_queue.empty()
                    or bool(team_a2ui_tasks)
            ):
                try:
                    item = await asyncio.wait_for(stream_queue.get(), timeout=0.1)
                except asyncio.TimeoutError:
                    continue

                event_type, data = item
                if event_type == "team_a2ui_finalized":
                    original_payload, decision, finalized = data
                    team_a2ui_tasks.pop(decision.key, None)
                    pending_final = team_a2ui_pending_finals.pop(decision.key, None)
                    if pending_final is not None:
                        team_a2ui_blocks.remember_finalized(
                            decision.key,
                            decision.raw_block,
                            finalized,
                        )
                        replay = team_a2ui_blocks.consume(
                            pending_final,
                            "chat.final",
                            str(pending_final.get("content") or ""),
                        )
                        if replay is not None and replay.raw_block:
                            _schedule_team_a2ui_block(pending_final, replay)
                            continue
                        replay_content = replay.replacement if replay is not None else None
                        output_payload = {
                            **pending_final,
                            "content": replay_content or finalized,
                            "session_id": session_id,
                        }
                    elif decision.finalize_whole_event:
                        output_payload = {
                            **original_payload,
                            "event_type": "chat.final",
                            "content": finalized,
                            "session_id": session_id,
                        }
                    else:
                        team_a2ui_blocks.remember_finalized(
                            decision.key,
                            decision.raw_block,
                            finalized,
                        )
                        output_payload = {
                            **original_payload,
                            "content": f"{finalized}{decision.trailing}",
                        }
                    output_payload["_team_a2ui_finalized"] = True
                    data = AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=output_payload,
                        is_complete=False,
                    )
                    event_type = "chunk"
                _yielded_from_queue += 1
                if _yielded_from_queue <= 3:
                    _pl = getattr(data, "payload", None) if event_type == "chunk" else None
                    _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""
                    logger.info(
                        "[JiuWenSwarm] consumer loop yield #%s: request_id=%s event_type=%s item_type=%s",
                        _yielded_from_queue, rid, _et, event_type,
                    )

                if event_type == "error":
                    if isinstance(data, asyncio.CancelledError):
                        logger.info("[JiuWenSwarm] 流式处理被中断: request_id=%s", rid)
                        raise data
                    # Surface exception class so consumers can classify
                    # failures structurally instead of regexing the message.
                    error_type = (
                        type(data).__name__ if isinstance(data, BaseException) else ""
                    )
                    error_payload: dict[str, Any] = {
                        "event_type": "chat.error",
                        "error": str(data),
                    }
                    if error_type:
                        error_payload["error_type"] = error_type
                    await _run_history_io(
                        append_history_record,
                        session_id=session_id,
                        request_id=rid,
                        channel_id=cid,
                        role="assistant",
                        event_type="chat.error",
                        content=str(data),
                        timestamp=time.time(),
                        mode=request.params.get("mode", "unknown"),
                        extra=_with_heartbeat_history_metadata(
                            {"error_type": error_type} if error_type else None,
                            request.params,
                        ),
                    )
                    completion_status = "error"
                    yield AgentResponseChunk(
                        request_id=rid,
                        channel_id=cid,
                        payload=error_payload,
                        is_complete=False,
                    )
                else:
                    if isinstance(data, AgentResponseChunk):
                        # The facade owns transport completion, including
                        # producer cleanup and post-processing after a nested stream.
                        data = _normalize_nested_stream_chunk(data)
                        if data is None:
                            continue
                        phase_payload = data.payload if isinstance(data.payload, dict) else {}
                        phase_event = phase_payload.get("event_type")
                        if phase_event == "chat.input_received":
                            await _persist_input_boundary(phase_payload)
                            output_phase_metadata["output_suppressed"] = True
                            yield data
                            continue
                        if phase_event == "chat.output_phase":
                            # An automatic Goal attempt changes model phase, not
                            # the visible bubble. Only consumed user input starts
                            # a new segment and closes the suppressed old tail.
                            if phase_payload.get("applied_input_ids"):
                                await _persist_pending_final_text()
                                await _persist_pending_reasoning()
                                output_phase_metadata = {}
                                durable_final_content = ""
                            output_phase_metadata["output_phase_id"] = phase_payload["output_phase_id"]
                        elif phase_payload.get("output_phase_id"):
                            # A stream-end final is visible even if steering was
                            # never consumed. Persist buffered hidden output with
                            # its own visibility before accepting that control.
                            if (
                                output_phase_metadata.get("output_suppressed")
                                and not phase_payload.get("output_suppressed")
                            ):
                                await _persist_pending_final_text()
                                await _persist_pending_reasoning()
                            output_phase_metadata = {
                                key: phase_payload[key] for key in ("output_phase_id", "output_suppressed")
                                if key in phase_payload
                            }
                        if isinstance(data.payload, dict):
                            payload_event_type = data.payload.get("event_type")
                            enriched_payload = _with_web_agent_template_payload(
                                data.payload,
                                request.params,
                                cid,
                                event_type=(
                                    payload_event_type
                                    if isinstance(payload_event_type, str)
                                    else None
                                ),
                            )
                            if enriched_payload is not data.payload:
                                data = replace(data, payload=enriched_payload)
                        if isinstance(data.payload, dict) and isinstance(data.payload.get("event_type"), str):
                            et = str(data.payload.get("event_type"))
                            if et == "chat.error":
                                completion_status = "error"
                                abort_terminal_status = "error"
                            waiting_for_user = waiting_for_user or et in USER_INTERACTION_EVENTS
                            _note_goal_stream_payload(et, data.payload)
                            should_record = (et.startswith("chat.") and et != "chat.moa_status") or et == "context.usage"
                            if et == "chat.subtask_update" and data.payload.get("_cua_cancel_history_persisted"):
                                payload = dict(data.payload)
                                payload.pop("_cua_cancel_history_persisted")
                                data = replace(data, payload=payload)
                                should_record = False
                            final_segment_started_at: float | None = None
                            final_segment_order = None
                            if not should_record and et == EventType.TEAM_MESSAGE.value:
                                should_record = True
                            if et == "context.compression_state":
                                await _run_history_io(
                                    _append_compact_history_from_payload,
                                    payload=data.payload,
                                    session_id=session_id,
                                    request_id=rid,
                                    channel_id=cid,
                                    mode=request.params.get("mode", "unknown"),
                                )

                            payload_content = str(data.payload.get("content", ""))
                            locally_finalized = bool(data.payload.get("_team_a2ui_finalized"))
                            if locally_finalized:
                                next_payload = dict(data.payload)
                                next_payload.pop("_team_a2ui_finalized", None)
                                data = replace(data, payload=next_payload)
                            if (
                                    is_team_mode
                                    and not locally_finalized
                                    and et in {"chat.delta", "chat.final"}
                            ):
                                direct_payloads, next_payload = _process_team_a2ui_payload(data.payload)
                                for direct_payload in direct_payloads:
                                    yield replace(
                                        data,
                                        payload=direct_payload,
                                        is_complete=False,
                                    )
                                if next_payload is None:
                                    continue
                                data = replace(data, payload=next_payload)
                                et = str(next_payload.get("event_type") or et)
                                payload_content = str(next_payload.get("content", ""))
                            a2ui_split = None
                            if (
                                    _should_probe_a2ui_stream(is_team_mode=is_team_mode)
                                    and et in {"chat.delta", "chat.final"}
                                    and payload_content
                            ):
                                a2ui_split = _split_a2ui_stream_content(a2ui_stream_probe, payload_content)
                                a2ui_stream_probe = _extend_a2ui_stream_probe(a2ui_stream_probe, payload_content)
                            if _should_defer_a2ui_processing_status(
                                    suppress_a2ui_stream=suppress_a2ui_stream,
                                    event_type=et,
                                    payload=data.payload,
                            ):
                                logger.info(
                                    "A2UI processing_status=false deferred until finalization: "
                                    "request_id=%s",
                                    rid,
                                )
                                continue
                            team_member_key = (
                                team_member_stream_key(data.payload) if is_team_mode else None
                            )
                            if team_member_key is not None:
                                if et == "chat.final":
                                    final_segment_started_at, final_segment_order = (
                                        team_member_history.text_segment_start(team_member_key)
                                    )
                                record_member_event = await _note_team_member_stream_event(
                                    team_member_key,
                                    et,
                                    data.payload,
                                    payload_content,
                                )
                                should_record = should_record and record_member_event
                            elif et == "chat.delta":
                                final_answer_chunks.append(payload_content)
                                if suppress_a2ui_stream or a2ui_split is not None:
                                    first_a2ui_suppression = not suppress_a2ui_stream
                                    if first_a2ui_suppression:
                                        logger.info(
                                            "A2UI stream suppression activated: request_id=%s event_type=%s",
                                            rid,
                                            et,
                                        )
                                    suppress_a2ui_stream = True
                                    if a2ui_split is not None and a2ui_split[0]:
                                        prefix_payload = dict(data.payload)
                                        prefix_payload["content"] = a2ui_split[0]
                                        yield AgentResponseChunk(
                                            request_id=data.request_id,
                                            channel_id=data.channel_id,
                                            payload=prefix_payload,
                                            is_complete=False,
                                        )
                                    if first_a2ui_suppression and not a2ui_pending_render_sent:
                                        yield _make_a2ui_pending_render_chunk(request_id=rid, channel_id=cid)
                                        a2ui_pending_render_sent = True
                                    continue
                                _note_durable_pending_final_delta(payload_content, data.payload)
                                should_record = False
                            elif et == "chat.llm_call_start" and data.payload.get("team_output_segment_id"):
                                await _persist_pending_final_text()
                            elif et == "chat.reasoning":
                                _note_durable_reasoning_delta(data.payload)
                                durable_pending_reasoning_chunks.append(payload_content)
                                should_record = False
                            elif et == "chat.tool_call" or et in USER_INTERACTION_EVENTS:
                                if is_proactive_request and et == "chat.tool_call":
                                    saw_proactive_tool_call_since_final = True
                                await _persist_pending_final_text()
                                if et in USER_INTERACTION_EVENTS:
                                    # A pause may have reasoning without any text or final.
                                    await _persist_pending_reasoning()
                            elif et == "chat.final":
                                if isinstance(data.payload, dict):
                                    ensure_final_mode_inplace(data.payload)
                                if suppress_a2ui_stream or a2ui_split is not None:
                                    first_a2ui_suppression = not suppress_a2ui_stream
                                    if first_a2ui_suppression:
                                        logger.info(
                                            "A2UI stream suppression activated: request_id=%s event_type=%s",
                                            rid,
                                            et,
                                        )
                                    suppress_a2ui_stream = True
                                    if first_a2ui_suppression and not a2ui_pending_render_sent:
                                        yield _make_a2ui_pending_render_chunk(request_id=rid, channel_id=cid)
                                        a2ui_pending_render_sent = True
                                    if payload_content:
                                        final_answer_content = payload_content
                                        final_answer_chunks.clear()
                                    _reset_durable_pending_final()
                                    continue
                                if is_proactive_request and payload_content:
                                    # proactive 话术轮判定（与 proactive_adapter 同规则）：
                                    # - 工具轮总结 final（该轮有 tool_call）：立即按普通气泡
                                    #   落盘，不带 proactive 标记；
                                    # - 第一个非工具轮非空 final（=推荐话术）：缓存为话术轮
                                    #   候选，等流结束才带 source/rec_id 落盘（否则工具轮
                                    #   总结/延续轮文本会带着 rec_id 落盘，刷新后被渲染成
                                    #   第二张推荐卡片——bug）；其后的非工具轮 final（如话术
                                    #   后的纯文本延续）不是交付物，立即落盘为普通气泡。
                                    _reset_durable_pending_final()
                                    final_segment_started_at = None
                                    final_answer_content = payload_content
                                    final_answer_chunks.clear()
                                    durable_final_content = payload_content
                                    if saw_proactive_tool_call_since_final:
                                        saw_proactive_tool_call_since_final = False
                                        await _persist_proactive_final_record(
                                            content=payload_content,
                                            payload=(
                                                dict(data.payload)
                                                if isinstance(data.payload, dict)
                                                else {}
                                            ),
                                            marked=False,
                                        )
                                    else:
                                        # 第一个非工具轮非空 final = 话术轮候选，缓存等
                                        # 流末带标记落盘；其后的非工具轮 final（如话术后的
                                        # 纯文本延续）不是交付物，立即落盘为普通气泡，
                                        # 不覆盖候选。
                                        if proactive_pending_final is None:
                                            proactive_pending_final = {
                                                "content": payload_content,
                                                "payload": (
                                                    dict(data.payload)
                                                    if isinstance(data.payload, dict)
                                                    else {}
                                                ),
                                            }
                                        else:
                                            await _persist_proactive_final_record(
                                                content=payload_content,
                                                payload=(
                                                    dict(data.payload)
                                                    if isinstance(data.payload, dict)
                                                    else {}
                                                ),
                                                marked=False,
                                            )
                                    should_record = False
                                # 先记住本段起始时刻：下面的 reset/flush 会把它清掉。
                                final_segment_started_at = durable_pending_final_started_at
                                final_segment_order = durable_pending_final_order
                                if payload_content:
                                    _reset_durable_pending_final()
                                else:
                                    # 空 final 只是收尾/拆气泡信号（Goal 中间态 final 被降级成
                                    # chat.delta、流末尾的兜底 final），气泡里留下的正文就是前面
                                    # 那些 delta。这里必须落盘同一份，否则历史里整段回答会消失。
                                    await _persist_pending_final_text()
                                    final_segment_started_at = None

                            if should_record and not skips_process_history(et):
                                payload_dict = dict(data.payload)
                                extra_fields = {k: v for k, v in payload_dict.items() if
                                                k not in ("event_type", "content")}
                                if payload_dict.get("output_phase_id"):
                                    # The stream clock is milliseconds. History owns its
                                    # seconds timestamp and first-delta position below.
                                    stream_timestamp = extra_fields.pop("timestamp")
                                    if et == "chat.final":
                                        extra_fields["completed_at"] = stream_timestamp / 1000
                                if et == "chat.final" and final_segment_order:
                                    extra_fields["output_order"] = final_segment_order
                                if et == EventType.TEAM_MESSAGE.value and "event" in payload_dict:
                                    event_data = payload_dict.get("event", {})
                                    if isinstance(event_data, dict):
                                        for k, v in event_data.items():
                                            if k not in ("type", "timestamp", "content"):
                                                extra_fields[k] = v
                                if et in {"chat.final", "chat.tool_call"}:
                                    extra_fields = (
                                        team_member_history.attach_reasoning(team_member_key, extra_fields)
                                        if team_member_key is not None
                                        else _attach_reasoning_content(extra_fields)
                                    )
                                # 透传 proactive 标记——刷新页面时前端靠 source 识别卡片
                                for pk in (
                                    "source",
                                    "proactive_type",
                                    "proactive_target",
                                    "automation",
                                    "proactive_rec_id",
                                ):
                                    if pk not in extra_fields and pk in request.params:
                                        extra_fields[pk] = request.params[pk]
                                if not isinstance(extra_fields, dict):
                                    extra_fields = {}
                                extra_fields = with_cross_session_history_metadata(
                                    _with_heartbeat_history_metadata(
                                        _with_web_agent_template_metadata(
                                            extra_fields,
                                            request.params,
                                            cid,
                                            event_type=et,
                                            payload=payload_dict,
                                        ),
                                        request.params,
                                    ),
                                    _cross_session_marker_from_params(request.params),
                                ) or {}
                                record_timestamp = resolve_final_record_timestamp(
                                    event_type=et,
                                    segment_started_at=(
                                        final_segment_started_at if et == "chat.final" else None
                                    ),
                                    extra_fields=extra_fields,
                                )
                                await _run_history_io(
                                    append_history_record,
                                    session_id=session_id,
                                    request_id=rid,
                                    channel_id=cid,
                                    role="assistant",
                                    event_type=et,
                                    content=data.payload.get("content") or data.payload.get("error") or "",
                                    timestamp=record_timestamp,
                                    extra=extra_fields if extra_fields else None,
                                    mode=request.params.get("mode", "unknown"),
                                )
                                if et == "chat.final" and team_member_key is None:
                                    durable_final_content = str(data.payload.get("content", ""))
                                    if not is_team_mode or data.payload.get("role") != "teammate":
                                        terminal_final_persisted = True
                            if et == "chat.final" and team_member_key is None:
                                next_final_content = str(data.payload.get("content", ""))
                                if next_final_content:
                                    final_answer_content = next_final_content
                                    final_answer_chunks.clear()
                        yield data
                    elif isinstance(data, dict) and isinstance(data.get("event_type"), str):
                        data = _with_web_agent_template_payload(
                            data,
                            request.params,
                            cid,
                        ) or data
                        et = str(data.get("event_type"))
                        if et == "chat.error":
                            completion_status = "error"
                            abort_terminal_status = "error"
                        waiting_for_user = waiting_for_user or et in USER_INTERACTION_EVENTS
                        _note_goal_stream_payload(et, data)
                        should_record = (et.startswith("chat.") and et != "chat.moa_status") or et == "context.usage"
                        if et == "chat.subtask_update" and data.get("_cua_cancel_history_persisted"):
                            data = dict(data)
                            data.pop("_cua_cancel_history_persisted")
                            should_record = False
                        final_segment_started_at = None
                        if not should_record and et == EventType.TEAM_MESSAGE.value:
                            should_record = True
                        if et == "context.compression_state":
                            await _run_history_io(
                                _append_compact_history_from_payload,
                                payload=data,
                                session_id=session_id,
                                request_id=rid,
                                channel_id=cid,
                                mode=request.params.get("mode", "unknown"),
                            )

                        payload_content = str(data.get("content", ""))
                        locally_finalized = bool(data.get("_team_a2ui_finalized"))
                        if locally_finalized:
                            data = dict(data)
                            data.pop("_team_a2ui_finalized", None)
                        if (
                                is_team_mode
                                and not locally_finalized
                                and et in {"chat.delta", "chat.final"}
                        ):
                            direct_payloads, next_payload = _process_team_a2ui_payload(data)
                            for direct_payload in direct_payloads:
                                yield AgentResponseChunk(
                                    request_id=rid,
                                    channel_id=cid,
                                    payload=direct_payload,
                                    is_complete=False,
                                )
                            if next_payload is None:
                                continue
                            data = next_payload
                            et = str(next_payload.get("event_type") or et)
                            payload_content = str(next_payload.get("content", ""))
                        a2ui_split = None
                        if (
                                _should_probe_a2ui_stream(is_team_mode=is_team_mode)
                                and et in {"chat.delta", "chat.final"}
                                and payload_content
                        ):
                            a2ui_split = _split_a2ui_stream_content(a2ui_stream_probe, payload_content)
                            a2ui_stream_probe = _extend_a2ui_stream_probe(a2ui_stream_probe, payload_content)
                        if _should_defer_a2ui_processing_status(
                                suppress_a2ui_stream=suppress_a2ui_stream,
                                event_type=et,
                                payload=data,
                        ):
                            logger.info(
                                "A2UI processing_status=false deferred until finalization: "
                                "request_id=%s",
                                rid,
                            )
                            continue
                        if et == "chat.final":
                            ensure_final_mode_inplace(data)
                        team_member_key = team_member_stream_key(data) if is_team_mode else None
                        if team_member_key is not None:
                            if et == "chat.final":
                                final_segment_started_at, _ = team_member_history.text_segment_start(
                                    team_member_key
                                )
                            record_member_event = await _note_team_member_stream_event(
                                team_member_key,
                                et,
                                data,
                                payload_content,
                            )
                            should_record = should_record and record_member_event
                        elif et == "chat.delta":
                            final_answer_chunks.append(payload_content)
                            if suppress_a2ui_stream or a2ui_split is not None:
                                first_a2ui_suppression = not suppress_a2ui_stream
                                if first_a2ui_suppression:
                                    logger.info(
                                        "A2UI stream suppression activated: request_id=%s event_type=%s",
                                        rid,
                                        et,
                                    )
                                suppress_a2ui_stream = True
                                if a2ui_split is not None and a2ui_split[0]:
                                    prefix_payload = dict(data)
                                    prefix_payload["content"] = a2ui_split[0]
                                    yield AgentResponseChunk(
                                        request_id=rid,
                                        channel_id=cid,
                                        payload=prefix_payload,
                                        is_complete=False,
                                    )
                                if first_a2ui_suppression and not a2ui_pending_render_sent:
                                    yield _make_a2ui_pending_render_chunk(request_id=rid, channel_id=cid)
                                    a2ui_pending_render_sent = True
                                continue
                            _note_durable_pending_final_delta(payload_content, data)
                            should_record = False
                        elif et == "chat.llm_call_start" and data.get("team_output_segment_id"):
                            await _persist_pending_final_text()
                        elif et == "chat.reasoning":
                            _note_durable_reasoning_delta(data)
                            durable_pending_reasoning_chunks.append(payload_content)
                            should_record = False
                        elif et == "chat.tool_call" or et in USER_INTERACTION_EVENTS:
                            if is_proactive_request and et == "chat.tool_call":
                                saw_proactive_tool_call_since_final = True
                            await _persist_pending_final_text()
                            if et in USER_INTERACTION_EVENTS:
                                await _persist_pending_reasoning()
                        elif et == "chat.final":
                            if suppress_a2ui_stream or a2ui_split is not None:
                                first_a2ui_suppression = not suppress_a2ui_stream
                                if first_a2ui_suppression:
                                    logger.info(
                                        "A2UI stream suppression activated: request_id=%s event_type=%s",
                                        rid,
                                        et,
                                    )
                                suppress_a2ui_stream = True
                                if first_a2ui_suppression and not a2ui_pending_render_sent:
                                    yield _make_a2ui_pending_render_chunk(request_id=rid, channel_id=cid)
                                    a2ui_pending_render_sent = True
                                if payload_content:
                                    final_answer_content = payload_content
                                    final_answer_chunks.clear()
                                _reset_durable_pending_final()
                                continue
                            if is_proactive_request and payload_content:
                                # 与第一分支（AgentResponseChunk）相同的 proactive
                                # 话术轮判定与延迟落盘（见上）。
                                _reset_durable_pending_final()
                                final_segment_started_at = None
                                final_answer_content = payload_content
                                final_answer_chunks.clear()
                                durable_final_content = payload_content
                                if saw_proactive_tool_call_since_final:
                                    saw_proactive_tool_call_since_final = False
                                    await _persist_proactive_final_record(
                                        content=payload_content,
                                        payload=dict(data),
                                        marked=False,
                                    )
                                else:
                                    # 同第一分支：第一个非工具轮 final 缓存为话术轮候选，
                                    # 其后的非工具轮 final 立即落盘为普通气泡，不覆盖。
                                    if proactive_pending_final is None:
                                        proactive_pending_final = {
                                            "content": payload_content,
                                            "payload": dict(data),
                                        }
                                    else:
                                        await _persist_proactive_final_record(
                                            content=payload_content,
                                            payload=dict(data),
                                            marked=False,
                                        )
                                should_record = False
                            final_segment_started_at = durable_pending_final_started_at
                            if payload_content:
                                _reset_durable_pending_final()
                            else:
                                # 同上：空 final 收尾时把气泡正文落盘，别丢历史。
                                await _persist_pending_final_text()
                                final_segment_started_at = None

                        if should_record and not skips_process_history(et):
                            extra_fields = {k: v for k, v in data.items() if k not in ("event_type", "content")}
                            if et == EventType.TEAM_MESSAGE.value and "event" in data:
                                event_data = data.get("event", {})
                                if isinstance(event_data, dict):
                                    for k, v in event_data.items():
                                        if k not in ("type", "timestamp", "content"):
                                            extra_fields[k] = v
                            if et in {"chat.final", "chat.tool_call"}:
                                extra_fields = (
                                    team_member_history.attach_reasoning(team_member_key, extra_fields)
                                    if team_member_key is not None
                                    else _attach_reasoning_content(extra_fields)
                                )
                            # 透传 proactive 标记——刷新页面时前端靠 source 识别卡片
                            for pk in (
                                "source",
                                "proactive_type",
                                "proactive_target",
                                "automation",
                                "proactive_rec_id",
                            ):
                                if pk not in extra_fields and pk in request.params:
                                    extra_fields[pk] = request.params[pk]
                            if not isinstance(extra_fields, dict):
                                extra_fields = {}
                            extra_fields = with_cross_session_history_metadata(
                                _with_heartbeat_history_metadata(
                                    _with_web_agent_template_metadata(
                                        extra_fields,
                                        request.params,
                                        cid,
                                        event_type=et,
                                        payload=data,
                                    ),
                                    request.params,
                                ),
                                _cross_session_marker_from_params(request.params),
                            ) or {}
                            record_timestamp = resolve_final_record_timestamp(
                                event_type=et,
                                segment_started_at=(
                                    final_segment_started_at if et == "chat.final" else None
                                ),
                                extra_fields=extra_fields,
                            )
                            await _run_history_io(
                                append_history_record,
                                session_id=session_id,
                                request_id=rid,
                                channel_id=cid,
                                role="assistant",
                                event_type=et,
                                content=data.get("content") or data.get("error") or "",
                                timestamp=record_timestamp,
                                extra=extra_fields if extra_fields else None,
                                mode=request.params.get("mode", "unknown"),
                            )
                            if et == "chat.final" and team_member_key is None:
                                durable_final_content = str(data.get("content", ""))
                                if not is_team_mode or data.get("role") != "teammate":
                                    terminal_final_persisted = True
                        if et == "chat.final" and team_member_key is None:
                            next_final_content = str(data.get("content", ""))
                            if next_final_content:
                                final_answer_content = next_final_content
                                final_answer_chunks.clear()
                        yield AgentResponseChunk(
                            request_id=rid,
                            channel_id=cid,
                            payload=data,
                            is_complete=False,
                        )
        except asyncio.CancelledError:
            logger.info("[JiuWenSwarm] 流式处理被中断: request_id=%s", rid)
            stream_aborted = True
            raise
        except GeneratorExit:
            logger.info("[JiuWenSwarm] 流式连接已关闭: request_id=%s", rid)
            stream_aborted = True
            raise
        except Exception:
            stream_aborted = True
            abort_terminal_status = "error"
            raise
        finally:
            try:
                # proactive 请求：流结束时把缓存的话术轮 final 补落（带 source/rec_id）。
                # 流里的非空 final 都被延迟到此刻按序落盘，只有最后一个非工具轮 final
                # （=推荐话术）带 proactive 标记，其余（工具轮总结/延续轮）为普通气泡。
                if is_proactive_request and proactive_pending_final is not None:
                    await _persist_proactive_final_record(
                        content=str(proactive_pending_final["content"]),
                        payload=proactive_pending_final["payload"],
                        marked=True,
                    )
                # Goal 还在跑时这条流不会收到收尾的 chat.final，气泡里已经展示的正文
                # 也就没有任何一处落盘。补一次，否则重新打开历史记录时这段回答凭空
                # 消失，和实时看到的不是一回事。非 Goal 流不进这里。
                if saw_goal_stream_output:
                    await _persist_pending_final_text()
                else:
                    # 非 Goal 异常结束（LLM 错误/断连，或流结束无收尾事件）时，pending
                    # reasoning 不会随 tool_call/final 落盘；补落一条，刷新后思考内容
                    # 与耗时终点（末帧时刻）都能恢复。正文 final 故意不落——半截回答
                    # 不该当 chat.final 写进历史。
                    await _persist_pending_reasoning()
            finally:
                # The adapter producer owns RuntimeOutputStream.  Cancelling and
                # awaiting it releases the runtime output lease and aborts the
                # in-flight round when the outer WebSocket consumer disappears.
                unfinished_a2ui_tasks = [
                    task for task in team_a2ui_tasks.values() if not task.done()
                ]
                for task in unfinished_a2ui_tasks:
                    task.cancel()
                if not stream_task.done():
                    stream_task.cancel()
                if stream_aborted:
                    terminal_status = abort_terminal_status
                    if terminal_status == "cancelled" and terminal_final_persisted:
                        terminal_status = "success"
                    _schedule_feedback_once(terminal_status)
                if unfinished_a2ui_tasks:
                    await asyncio.gather(*unfinished_a2ui_tasks, return_exceptions=True)
                try:
                    await stream_task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    # run_stream_task normally converts producer failures into a
                    # queue item.  Do not let a cleanup failure mask cancellation.
                    logger.debug(
                        "[JiuWenSwarm] stream producer cleanup failed: request_id=%s",
                        rid,
                        exc_info=True,
                    )

        # A producer may cancel itself without the outer WebSocket consumer
        # being cancelled.  Keep that terminal state out of the bounded queue
        # (which may be full after a disconnect), but preserve the public
        # cancellation contract once all already-produced chunks are drained.
        if producer_cancellation is not None:
            _schedule_feedback_once(
                "success" if terminal_final_persisted else "cancelled"
            )
            raise producer_cancellation

        assistant_message = final_answer_content or "".join(final_answer_chunks)
        try:
            finalized_assistant_message = await finalize_assistant_response_if_a2ui(
                assistant_message,
                channel=cid,
                user_query=user_turn.text,
                request_id=rid or "",
                repair_call=repair_call,
                retry_without_a2ui_call=retry_without_a2ui_call,
            )
        except asyncio.CancelledError:
            _schedule_feedback_once(
                "success" if terminal_final_persisted else "cancelled"
            )
            raise
        except Exception:
            _schedule_feedback_once("error")
            raise
        if finalized_assistant_message and (
                finalized_assistant_message != assistant_message or suppress_a2ui_stream
        ):
            history_metadata: dict[str, Any] = {}
            for key in (
                "source",
                "proactive_type",
                "proactive_target",
                "automation",
                "proactive_rec_id",
            ):
                if key in request.params:
                    history_metadata[key] = request.params[key]
            await _run_history_io(
                append_history_record,
                session_id=session_id,
                request_id=rid,
                channel_id=cid,
                role="assistant",
                event_type="chat.final",
                content=finalized_assistant_message,
                timestamp=time.time(),
                extra=_with_heartbeat_history_metadata(
                    _with_web_agent_template_metadata(
                        _attach_reasoning_content(history_metadata),
                        request.params,
                        cid,
                        event_type="chat.final",
                    ),
                    request.params,
                ),
                mode=request.params.get("mode", "unknown"),
            )
            final_answer_content = finalized_assistant_message
            final_answer_chunks = []
            _schedule_feedback_once(completion_status)
            final_chunk = _make_a2ui_final_chunk(
                request_id=rid,
                channel_id=cid,
                session_id=session_id,
                content=finalized_assistant_message,
            )
            enriched_payload = _with_web_agent_template_payload(
                final_chunk.payload,
                request.params,
                cid,
            )
            if enriched_payload is not final_chunk.payload:
                final_chunk = replace(final_chunk, payload=enriched_payload)
            yield final_chunk

        _schedule_feedback_once(completion_status)

        # cloud memory: after chat hook
        if memory_mode == "cloud" and not plugin_owns_memory:
            assistant_message = final_answer_content or "".join(final_answer_chunks)
            after_ctx = MemoryHookContext(
                session_id=request.session_id or "default",
                request_id=request.request_id or "",
                channel_id=request.channel_id,
                agent_name="main_agent",
                workspace_dir=str(get_agent_home_dir()),
                assistant_message=assistant_message,
                extra=request.params,
            )
            await ExtensionRegistry.get_instance().trigger(AgentServerHookEvents.MEMORY_AFTER_CHAT, after_ctx)

        # auto memory: extract memories after conversation ends
        # 需要 auto_memory_enabled 和 memory.enabled 都为 true 才触发
        mode = request.params.get("mode", "code") if isinstance(request.params, dict) else "code"
        config = get_config()
        if not plugin_owns_memory and is_auto_memory_enabled(mode, config) and is_memory_enabled(mode, config):
            _trigger_auto_memory_extraction(adapter, request, session_id, is_stream=True)

        if completion_receipt is not None:
            await _await_history_receipt(completion_receipt)

        # Gateway does not synthesize processing=false for command.goal streams.
        # Emit a Goal-specific terminal marker plus the normal status frame only
        # after this physical stream observed the same logical Goal/revision that
        # is terminal in the live store. The Goal marker survives Gateway sibling
        # suppression; the status frame clears Gateway busy state when unblocked.
        current_goal_adapter = _goal_stream_session_adapter(adapter, session_id)
        current_goal_terminal_snapshot = (
            _current_goal_stream_terminal_snapshot(
                current_goal_adapter or goal_stream_state_adapter,
                session_id,
            )
            if goal_stream_terminal_observed is True
            and (current_goal_adapter is not None or goal_stream_state_adapter is not None)
            else (None, None, None)
        )
        current_goal_terminal_state, current_goal_id, current_goal_revision = (
            current_goal_terminal_snapshot
        )
        terminal_identity_matches = _goal_stream_terminal_identity_matches(
            goal_stream_goal_id,
            goal_stream_goal_revision,
            current_goal_id,
            current_goal_revision,
        )
        goal_terminal_chunks = _web_goal_stream_terminal_chunks(
            request,
            session_id,
            True
            if goal_stream_terminal_observed is True
            and current_goal_terminal_state is True
            and terminal_identity_matches
            else None,
            goal=(
                None
                if current_goal_id is None
                else goal_stream_terminal_goal
            ),
            goal_id=goal_stream_goal_id,
            goal_revision=goal_stream_goal_revision,
        )
        for goal_terminal_chunk in goal_terminal_chunks:
            yield goal_terminal_chunk

        yield AgentResponseChunk(
            request_id=rid,
            channel_id=cid,
            payload={"is_complete": True},
            is_complete=True,
        )

    # ---------- 实例获取 ----------

    def get_instance(self):
        return self._adapter._instance

    async def ensure_instance(self):
        """Return the adapter's DeepAgent, building the root one on first use.

        ``get_instance`` stays a plain accessor and may return None before the
        root DeepAgent has been built; callers that need a live handle outside
        the chat path should await this instead.

        Returns:
            The DeepAgent instance, or None when there is no adapter yet (the
            stateless-RPC fallback wrapper never calls ``create_instance``) or
            the adapter cannot build one.
        """
        if self._adapter is None:
            return None
        return await self._adapter.ensure_instance()

    def get_live_session_instance(self, session_id: str | None):
        """Return the DeepAgent already running ``session_id``, if any.

        Returns None when no adapter exists, when the adapter predates this
        accessor, or when the session has not started a child adapter yet.
        """
        adapter = self._adapter
        if adapter is None:
            return None
        getter = getattr(adapter, "get_live_session_instance", None)
        if getter is None:
            return None
        return getter(session_id)

    async def prepare_live_session_instance(self, request: AgentRequest) -> Any:
        """Prepare the request-bound plan session only for a native MoA turn."""
        requires = getattr(self._adapter, "requires_moa_plan_session", None)
        if not callable(requires):
            return NotImplemented
        needs_preparation = requires(request)
        if inspect.isawaitable(needs_preparation):
            needs_preparation = await needs_preparation
        if not needs_preparation:
            return NotImplemented

        adapter = self._ensure_adapter(mode=self._adapter_mode_for_request(request))
        prepare = getattr(adapter, "prepare_live_session_instance", None)
        if not callable(prepare):
            return NotImplemented
        binding = None
        resolver = getattr(adapter, "resolve_runtime_binding", None)
        if request.req_method is ReqMethod.CHAT_SEND and callable(resolver):
            params = request.params if isinstance(request.params, dict) else {}
            binding = resolver(request.session_id or "default", params)
            if isinstance(binding, dict) and binding.get("kind") == "external_harness":
                return NotImplemented
            request.trusted_runtime_binding = binding
        try:
            return await prepare(
                request,
                runtime_binding=binding,
                mcp_needed=compute_chat_send_mcp_needed(request.params),
            )
        except Exception as exc:
            from jiuwenswarm.runtime.events import MoARequestPreparationError

            raise MoARequestPreparationError(str(exc), code=getattr(exc, "code", None)) from exc

    async def ensure_live_session_instance(self, session_id: str | None):
        """Start the session-scoped adapter if needed and return its DeepAgent.

        Used by plan-mode sync so the first turn writes ``plan_mode`` onto the
        same Session the upcoming ``chat.send`` will invoke, not a throwaway.
        """
        adapter = self._adapter
        if adapter is None:
            return None
        starter = getattr(adapter, "ensure_live_session_instance", None)
        if starter is None:
            return self.get_live_session_instance(session_id)
        return await starter(session_id)

    # --- Phase-2: targeted single-MCP control (forwarded to the deep adapter) ---
    async def apply_mcp_change(self, name: str, action: str, *, enabled: bool = True) -> bool:
        """Apply a single-MCP change without a full config reload.

        action ∈ {"add", "remove", "toggle"}.
        - add: register the MCP (spawn stdio / connect SSE-HTTP)
        - remove: unregister (disconnect)
        - toggle: enable=register / disable=unregister

        Returns True if the adapter applied it. The adapter reads the merged
        get_mcp_servers() list (config.yaml + state.json), so a state.json
        write done just before this call is visible.
        """
        adapter = self._adapter
        if adapter is None:
            return False
        if action == "add" or (action == "toggle" and enabled):
            return bool(await adapter.register_mcp_by_name(name))
        if action == "remove" or (action == "toggle" and not enabled):
            return bool(await adapter.unregister_mcp_by_name(name))
        return False

    async def reconcile_session_mcp(
        self,
        session_id: str | None,
        needed: list[str] | None,
        *,
        model_name: str | None = None,
        history_before_request_id: str | None = None,
        execution_request: AgentRequest | None = None,
        runtime_binding: dict[str, Any] | None = None,
        moa_enabled: bool | None = None,
        model_selection: Any = None,
        moa_can_access: Any = None,
        retain_moa_snapshot: bool = False,
    ) -> None:
        """Reconcile this session's MCP set to ``needed`` (idempotent diff).

        Session-level enable driven by chat.send: callers should pass the union
        of ``params.mcp`` and connectors from ``agent_template_name`` /
        ``plugin_names`` (see ``compute_chat_send_mcp_needed``). ``None`` /
        ``[]`` both clear the session's selection. See
        ``JiuWenSwarmDeepAdapter.reconcile_session_mcp`` for the diff logic.
        ``history_before_request_id`` keeps a lazily-created session adapter
        from restoring the current chat.send as disk history.
        """
        adapter = self._adapter
        if adapter is None:
            return
        reconcile = getattr(adapter, "reconcile_session_mcp", None)
        if reconcile is None:
            # Adapter doesn't support session-level MCP (e.g. a stub/mock
            # adapter) — session-level enable is a no-op for it.
            return
        parameters = {}
        accepts_kwargs = False
        try:
            parameters = inspect.signature(reconcile).parameters
        except (TypeError, ValueError):
            # Preserve the previous fallback for opaque callables. Production
            # adapters are Python methods and take the inspected branch below.
            supported_kwargs = {"model_name": model_name}
        else:
            accepts_kwargs = any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
            supported_kwargs = {}
            if "model_name" in parameters or accepts_kwargs:
                supported_kwargs["model_name"] = model_name
            if "history_before_request_id" in parameters or accepts_kwargs:
                supported_kwargs["history_before_request_id"] = (
                    history_before_request_id
                )
            if execution_request is not None and "execution_request" in parameters:
                supported_kwargs["execution_request"] = execution_request
            if "runtime_binding" in parameters or accepts_kwargs:
                supported_kwargs["runtime_binding"] = runtime_binding
            if model_selection is not None and ("model_selection" in parameters or accepts_kwargs):
                supported_kwargs["model_selection"] = model_selection
            if moa_enabled is not None and ("moa_enabled" in parameters or accepts_kwargs):
                supported_kwargs["moa_enabled"] = moa_enabled
            if moa_can_access is not None and ("moa_can_access" in parameters or accepts_kwargs):
                supported_kwargs["moa_can_access"] = moa_can_access
            if retain_moa_snapshot and ("retain_moa_snapshot" in parameters or accepts_kwargs):
                supported_kwargs["retain_moa_snapshot"] = True
        await reconcile(session_id, needed, **supported_kwargs)

    @staticmethod
    async def _resolve_runtime_binding_for_request(
        adapter: AgentAdapter,
        request: AgentRequest,
        session_id: str,
    ) -> dict[str, Any] | None:
        """Resolve one chat's runtime before any session-child side effects."""
        if request.req_method is not ReqMethod.CHAT_SEND:
            # Stamp absence so deep-adapter paths can getattr safely.
            request.trusted_runtime_binding = None
            return None
        resolver = getattr(adapter, "resolve_runtime_binding", None)
        if not callable(resolver):
            request.trusted_runtime_binding = None
            return None
        params = request.params if isinstance(request.params, dict) else {}
        runtime_binding = resolver(session_id, params)
        if inspect.isawaitable(runtime_binding):
            runtime_binding = await runtime_binding
        request.trusted_runtime_binding = runtime_binding
        return runtime_binding

    def sync_mcp_credentials(self) -> bool:
        """Sync connected MCPs' tokens into os.environ (skill scripts).

        Forwarded to the deep adapter. os.environ is process-global, so a
        single live agent's sync covers the whole process; called from the
        connect/disconnect handlers after a state.json write. Returns False
        when no adapter is live yet (cold-start race) so the caller can fall
        through to another live agent.
        """
        adapter = self._adapter
        if adapter is None:
            return False
        sync = getattr(adapter, "_sync_mcp_credentials_environment", None)
        if sync is None:
            return False
        return bool(sync())

    def clear_mcp_credentials(self, name: str) -> bool:
        """Clear a disconnected MCP's token env vars.

        Returns False when no adapter is live yet so the caller can fall
        through to another live agent.
        """
        adapter = self._adapter
        if adapter is None:
            return False
        clear = getattr(adapter, "_clear_mcp_credentials_environment", None)
        if clear is None:
            return False
        clear(name)
        return True

    async def refresh_skill_rails(self) -> None:
        """Reload SkillUseRail so newly installed/uninstalled MCP bundled
        skills surface to the agent without a full reload.

        Called from the connect/disconnect handlers after skill_installer
        copies/removes skill dirs. Without this the agent's SkillUseRail keeps
        its cached skill set and the MCP's skills stay invisible even though
        the files are on disk.
        """
        adapter = self._adapter
        if adapter is None:
            return
        refresh = getattr(adapter, "refresh_skill_rails", None)
        if refresh is not None:
            await refresh()

    async def apply_package_change_to_session_adapters(
        self,
        operation: str,
        config_path: str,
    ) -> None:
        """Propagate a harness package load/unload to all live session adapters."""
        adapter = self._adapter
        if adapter is None:
            return
        method = getattr(adapter, "apply_package_change_to_session_adapters", None)
        if method is None:
            return
        await method(operation, config_path)

    async def apply_rsi_harness_install(
        self,
        operation: str,
        *,
        config_path: str,
        installation_id: str,
    ) -> dict[str, Any]:
        """Apply an RSI-published Harness through the adapter-owned LoadRecord."""

        adapter = self._adapter
        if adapter is None:
            return {"status": "SKIPPED", "resources": []}
        method = getattr(adapter, "apply_rsi_harness_install", None)
        if method is None:
            return {"status": "SKIPPED", "resources": []}
        return await method(
            operation,
            config_path=config_path,
            installation_id=installation_id,
        )

    async def _unload_live_equipment(self, kind: str, package_id: str) -> None:
        """Unload a catalog package from live session adapters before delete.

        Missing adapter is a no-op (nothing loaded). Unload errors propagate
        so uninstall does not delete the package.
        """
        adapter = getattr(self, "_adapter", None)
        unload = getattr(adapter, "unload_equipment_if_loaded", None)
        if unload is None:
            return
        await unload(kind, package_id)

    async def _prepare_live_plugin_replacement(self, package_id: str) -> Any:
        """Detach idle plugins and retain a rollback for all live selections."""
        adapter = getattr(self, "_adapter", None)
        prepare = getattr(adapter, "prepare_plugin_replacement", None)
        if prepare is not None:
            return await prepare(package_id)
        return None

    async def compress_context(
            self,
            session_id: str,
            session: Any = None,
            *,
            return_state: bool = False,
            processor_types: list[str] | None = None,
            # TODO(compact): Reserve instructions until native integration resumes.
            # instructions: str | None = None,
    ) -> dict[str, Any]:
        """主动触发上下文压缩。

        Args:
            session_id: 会话ID
            session: Session 对象（可选）
            processor_types: 可选的上下文压缩处理器白名单

        Returns:
            包含压缩结果的字典:
            - result: "busy" | "compressed" | "noop"
            - stats: 压缩成功且前后统计可用时返回压缩统计信息
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.compress_context(
            session_id=session_id,
            session=session,
            return_state=return_state,
            processor_types=processor_types,
            # instructions=instructions,
        )

    async def get_context_usage(self, session_id: str) -> dict[str, Any]:
        """获取当前上下文窗口占用统计。

        - 上下文窗口总量与当前占用量
        - 系统提示词、对话消息、工具定义各自的 token 消耗
        - 上下文窗口占用百分比

        Args:
            session_id: 会话ID

        Returns:
            包含上下文使用情况统计的字典
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.get_context_usage(session_id=session_id)

    async def get_context_usage_event(
        self,
        session_id: str,
        *,
        request_id: str,
    ) -> dict[str, Any] | None:
        """Build a local usage event after an out-of-band context change."""
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        build_event = getattr(adapter, "get_context_usage_event", None)
        if not callable(build_event):
            return None
        return await build_event(session_id=session_id, request_id=request_id)

    async def generate_recap(
        self,
        session_id: str,
        current_mode: str | None = None,
    ) -> dict[str, Any]:
        """生成会话快速回顾（read-only，不修改对话历史）。

        取最近30条消息 → fast model → 1-2句摘要。

        Args:
            session_id: 会话ID
            current_mode: 触发 recap 时的 canonical runtime mode。

        Returns:
            包含 recap 结果的字典:
            - status: "ok" | "no_turn" | "aborted" | "failed"
            - summary: 摘要文本（仅当 status == "ok" 时）
            - error: 错误信息（仅当 status == "failed" 时）
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.generate_recap(
            session_id=session_id,
            current_mode=current_mode,
        )

    async def compact_partial(
        self,
        session_id: str,
        turn_index: int,
        direction: str = "from",
    ) -> dict[str, Any]:
        """部分对话压缩 — 对指定 turn 之前或之后的消息进行 LLM 摘要。

        Args:
            session_id: 会话ID
            turn_index: 基准 turn 号
            direction: "from" (摘要 turn 及之后) 或 "up_to" (摘要 turn 之前)

        Returns:
            包含压缩结果的字典:
            - status: "ok" | "no_turn" | "failed"
            - summary: 摘要文本（仅当 status == "ok" 时）
            - summarized_count: 被摘要的消息数
            - error: 错误信息（仅当 status == "failed" 时）
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.compact_partial(
            session_id=session_id,
            turn_index=turn_index,
            direction=direction,
        )

    async def generate_btw_answer(self, session_id: str, question: str) -> dict[str, Any]:
        """回答 /btw 侧问题：独立、无工具、单轮 LLM 查询。

        将最近对话上下文 + 用户问题发送给模型，模型仅基于已有上下文回答，
        不使用工具、不修改对话历史。

        Args:
            session_id: 会话ID
            question: 用户侧问题

        Returns:
            包含 btw 结果的字典:
            - status: "ok" | "no_context" | "failed"
            - answer: 回答文本（仅当 status == "ok" 时）
            - error: 错误信息（仅当 status == "failed" 时）
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.generate_btw_answer(session_id=session_id, question=question)

    # ---------- 资源清理 ----------

    async def cancel_session_tasks(self, session_id: str) -> None:
        """Cancel and join request tasks without treating idle caches as work."""
        cancel = getattr(self._adapter, "cancel_session_tasks", None)
        if callable(cancel):
            await cancel(session_id)

    async def cleanup_session_runtime(self, session_id: str) -> bool:
        """Release in-memory runtime owned by one session while keeping persisted history."""
        processor_cleaned = await self._session_manager.close_session(session_id)
        adapter = self._adapter
        if adapter is None:
            return processor_cleaned
        cleanup_fn = getattr(adapter, "cleanup_session_adapter", None)
        if not callable(cleanup_fn):
            return processor_cleaned
        adapter_cleaned = bool(await cleanup_fn(session_id))
        return processor_cleaned or adapter_cleaned

    def has_session_runtime(self, session_id: str | None = None) -> bool:
        """Return whether this facade still owns session-scoped runtime."""
        if self._session_manager.has_session_runtime(session_id):
            return True
        adapter = self._adapter
        if adapter is None:
            return False
        has_runtime = getattr(adapter, "has_session_runtime", None)
        if not callable(has_runtime):
            return True
        if session_id is None:
            return bool(has_runtime())
        return bool(has_runtime(session_id))

    def has_active_goal(self, session_id: str) -> bool:
        """Inspect existing Goal work without creating or attaching a session."""
        checker = getattr(self._adapter, "has_active_goal", None)
        return bool(callable(checker) and checker(session_id))

    async def pending_interactions(self, session_id: str) -> list[dict[str, Any]]:
        """What this Session's paused turn still asks, as the events that asked it."""
        return await self._adapter.pending_interactions(session_id) if self._adapter is not None else []

    def get_session_workspace_paths(self, session_id: str) -> RuntimeWorkspacePaths | None:
        """Inspect an already-bound session without initializing an adapter."""
        getter = getattr(self._adapter, "get_session_workspace_paths", None)
        return getter(session_id) if callable(getter) else None

    def has_auto_permission_session(self, session_id: str | None) -> bool:
        adapter = self._adapter
        checker = getattr(adapter, "has_auto_permission_session", None)
        return bool(callable(checker) and checker(session_id))

    def validate_auto_permission_workspace_request(self, request: AgentRequest) -> None:
        adapter = self._adapter
        validator = getattr(
            adapter, "validate_auto_permission_workspace_request", None
        )
        if callable(validator):
            validator(request)

    async def cancel_inflight_work(
        self,
        log_prefix: str = "[gateway disconnect] ",
        *,
        exclude_session_ids: set[str] | None = None,
    ) -> None:
        """Gateway 与 AgentServer 的 WebSocket 断开时调用：取消 session 流式任务并中止 adapter 内层循环。"""
        protected = set(exclude_session_ids or ())
        await self._session_manager.cancel_all_session_tasks(
            log_prefix,
            exclude_session_ids=protected,
        )
        adapter = self._adapter
        if adapter is None:
            return
        abort_fn = getattr(adapter, "abort_on_gateway_disconnect", None)
        if not callable(abort_fn):
            return
        try:
            await abort_fn(exclude_session_ids=protected)
        except Exception:
            logger.exception("[JiuWenSwarm] adapter.abort_on_gateway_disconnect failed")

    async def cleanup(self) -> None:
        """清理资源，准备销毁实例.

        每次 initialize 重建 agent 时调用。
        不清理记忆数据（记忆数据保留在文件系统中）。
        """
        logger.info("[JiuWenSwarm] cleanup: 清理资源")
        await self._session_manager.close_all_sessions()

        if self._adapter is not None:
            try:
                if hasattr(self._adapter, "cleanup"):
                    await self._adapter.cleanup()
            except Exception as e:
                logger.warning("[JiuWenSwarm] Adapter cleanup failed: %s", e)
            self._adapter = None

        logger.info("[JiuWenSwarm] cleanup: 完成")


# Keep wildcard imports compatible with the previously eager Skill exports.
__all__ = sorted({name for name in globals() if not name.startswith("_")} | set(_LAZY_SKILL_EXPORTS))
