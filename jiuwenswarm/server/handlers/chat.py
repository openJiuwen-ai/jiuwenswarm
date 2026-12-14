# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""聊天域 handler"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary, WeakValueDictionary

from jiuwenswarm.agents.harness.team.team_memory_scope import (
    TeamMemoryLifecycleError,
    shared_team_memory_lifecycle,
)
from jiuwenswarm.common.cleanup_retry import CleanupRetry
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
)
from jiuwenswarm.common.e2a.wire_codec import encode_agent_response_for_wire
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers._shared import (
    _apply_resolved_mode_to_request,
    _effective_config_for_request,
    _is_team_metadata_mode,
    _plan_active_sessions,
    _plan_exited_sessions,
    _request_query_text,
    _request_user_id,
    _session_team_binding_lock,
    _sessions_dir_for_request,
    _uses_tenant_pool,
    resolve_agent_request_mode,
    resolve_request_project_dir,
)
from jiuwenswarm.server.handlers.team import _create_generated_team_binding
from jiuwenswarm.server.utils.utils import is_team_params

logger = logging.getLogger(__name__)
_STREAM_CANCEL_WAIT_SECONDS = 5.0
_CLEANUP_RETRY_SECONDS = 30.0
_CANCEL_STARTED: WeakKeyDictionary[asyncio.Task, CleanupRetry] = WeakKeyDictionary()


@dataclass
class _DisconnectCleanup:
    # Keep the registry alive while its identity is used as the key.
    registry: dict
    started: float = field(default_factory=time.monotonic)
    remaining: set = field(default_factory=set)
    task: asyncio.Task | None = None


_DISCONNECT_CLEANUPS: dict[tuple[int, str], _DisconnectCleanup] = {}


def _released(task: asyncio.Task) -> bool:
    retry = _CANCEL_STARTED.get(task)
    return retry is not None and retry.released


def pending_cancel_age(services, sid: str) -> float | None:
    registry = getattr(services, "session_stream_tasks", None)
    if registry is None:
        return None
    cleanup = _DISCONNECT_CLEANUPS.get((id(registry), sid))
    if cleanup and (cleanup.task is None or not cleanup.task.done()):
        return time.monotonic() - cleanup.started
    for task in registry.get(sid, {}):
        if task.done() or _released(task):
            continue
        retry = _CANCEL_STARTED.get(task)
        if retry is None and task.cancelling():
            # Transport cancellation outside chat.interrupt: observe without re-cancelling.
            retry = CleanupRetry(task, None, f"transport session={sid}")
            _CANCEL_STARTED[task] = retry
        if retry is not None and (task.cancelling() or retry.retry_enabled):
            return time.monotonic() - retry.started
    return None


def _cancel_stream(task: asyncio.Task, sid: str = "") -> None:
    retry = _CANCEL_STARTED.get(task)
    if retry is None:
        _CANCEL_STARTED[task] = CleanupRetry(task, _CLEANUP_RETRY_SECONDS, f"chat session={sid}")
    elif retry.retry_enabled or retry.released:
        retry.retry_if_due(task)
        return
    else:
        retry.enable_retry(task, _CLEANUP_RETRY_SECONDS)
    if not task.cancelling():
        task.cancel()


def _defer_disconnect_cleanup(ctx, request, pending, sid):
    registry = ctx.services.session_stream_tasks
    key = (id(registry), sid)
    state = _DISCONNECT_CLEANUPS.get(key)
    if state is None or (state.task is not None and state.task.done()):
        state = _DisconnectCleanup(registry)
        _DISCONNECT_CLEANUPS[key] = state

    def discard(*_):
        if _DISCONNECT_CLEANUPS.get(key) is state:
            _DISCONNECT_CLEANUPS.pop(key)

    async def settle():
        try:
            if any(not task.done() and not _released(task) for task in registry.get(sid, {})):
                logger.warning("Skip stale disconnect cleanup for active session=%s", sid)
                return
            async with asyncio.timeout(_CLEANUP_RETRY_SECONDS):
                await _cleanup_client_disconnect_session_runtime(ctx, request)
        except TimeoutError:
            logger.warning("Deferred disconnect cleanup timed out: session=%s", sid)

    def stream_done(task):
        state.remaining.discard(task)
        if not state.remaining and _DISCONNECT_CLEANUPS.get(key) is state:
            state.task = asyncio.create_task(settle())
            state.task.add_done_callback(discard)
            watch = CleanupRetry(state.task, None, f"disconnect session={sid}")
            watch.on_release = discard

    if state.task is not None:
        return
    for task in set(pending) - state.remaining:
        state.remaining.add(task)
        retry = _CANCEL_STARTED.get(task)
        if retry is not None:
            retry.on_release = discard
        task.add_done_callback(stream_done)


def _is_client_disconnect_cancel_request(request: AgentRequest) -> bool:
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    return (
        str(metadata.get(E2A_INTERNAL_CANCEL_SOURCE_KEY) or "").strip()
        == E2A_CANCEL_SOURCE_CLIENT_DISCONNECT
    )


async def _cleanup_client_disconnect_session_runtime(ctx, request: AgentRequest) -> bool:
    params = request.params if isinstance(request.params, dict) else {}
    session_id = str(request.session_id or params.get("session_id") or "").strip()
    if not session_id:
        return False
    channel_id = request.channel_id or "default"
    try:
        cleaned = await ctx.services.agent_manager.cleanup_session_runtime(
            channel_id=channel_id,
            session_id=session_id,
        )
        logger.info(
            "[AgentWebSocketServer] client disconnect session runtime cleanup: "
            "channel_id=%s session_id=%s cleaned=%s",
            channel_id,
            session_id,
            cleaned,
        )
        return True
    except Exception as exc:
        logger.warning(
            "[AgentWebSocketServer] client disconnect session runtime cleanup failed: "
            "channel_id=%s session_id=%s error=%s",
            channel_id,
            session_id,
            exc,
        )
        return False
    finally:
        # Persisted history remains on disk, but this connection-scoped
        # marker must not grow with every short-lived TUI process. Mode
        # locks are weakly cached and disappear automatically after their
        # last active/waiting user releases them.
        _plan_exited_sessions.discard(session_id)
        _plan_active_sessions.discard(session_id)


def _cancel_target_request_ids(params: dict[str, Any]) -> set[str]:
    """取消请求携带的目标执行身份；空集合 = 未提供身份，沿用会话级语义。"""
    targets: set[str] = set()
    single = params.get("request_id")
    if isinstance(single, str) and single.strip():
        targets.add(single.strip())
    many = params.get("request_ids")
    if isinstance(many, (list, tuple, set, frozenset)):
        targets.update(
            item.strip()
            for item in many
            if isinstance(item, str) and item.strip()
        )
    return targets


def _build_interrupt_result_response(
    request: AgentRequest,
    *,
    intent: str,
    success: bool,
    message: str,
    code: str = "",
    has_active_task: bool | None = None,
) -> AgentResponse:
    """构造 ``chat.interrupt_result`` 响应（与 team 短路同形）。"""
    payload: dict[str, Any] = {
        "event_type": "chat.interrupt_result",
        "intent": intent,
        "success": success,
        "message": message,
    }
    if code:
        payload["code"] = code
    if has_active_task is not None:
        payload["has_active_task"] = has_active_task
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload=payload,
        metadata=request.metadata,
    )


async def _send_dispatched_interrupt(
    ctx: RequestContext, request: AgentRequest, intent: str, response: AgentResponse,
) -> None:
    """Keep adapter success separate from the final ACK consumed by Relay."""
    if (
        intent in ("cancel", "supplement")
        and isinstance(response.payload, dict)
        and response.payload.get("success") is False
    ):
        # Existing Relay versions inspect only the wire-level ok flag.
        response = replace(response, ok=False)
    await ctx.sink.send_wire(
        encode_agent_response_for_wire(response, response_id=request.request_id)
    )


def _build_team_interrupt_response(
    request: AgentRequest,
    *,
    intent: str,
    success: bool,
    message: str,
) -> AgentResponse:
    """Build a chat.interrupt_result response for the team-mode short-circuit.

    Mirrors the payload shape of ``JiuWenSwarm._build_interrupt_result_response``
    (interface.py:2086) — event_type/intent/success/message — without reaching
    into that class's protected API from a handler module (G.CLS.11).
    """
    return _build_interrupt_result_response(
        request,
        intent=intent,
        success=success,
        message=message,
    )


def _find_tenant_pool_agent_owning_session(
    tenant_manager: Any,
    session_id: str | None,
) -> Any | None:
    """在租户 AgentManager 中定位持有该 session 的 JiuWenSwarm。

    cancel 请求不带 project_dir，按 (channel, mode, project) 缓存键查会查不到
    或命中其它会话的 agent。agent 本身按 project 键缓存、session adapter 按
    session_id 缓存在其根 adapter 的 ``_session_adapters`` 里，因此按 session
    归属定位才能把 cancel 送到正确的 ``process_interrupt``。
    """
    target_sid = str(session_id or "").strip()
    if not target_sid:
        return None
    for channel_agents in getattr(tenant_manager, "agents", {}).values():
        if not isinstance(channel_agents, dict):
            continue
        for agent in channel_agents.values():
            adapter = getattr(agent, "_adapter", None)
            session_adapters = getattr(adapter, "_session_adapters", None)
            if isinstance(session_adapters, dict) and target_sid in session_adapters:
                return agent
    return None


async def _handle_tenant_pool_cancel(
    ctx: RequestContext,
    request: AgentRequest,
    *,
    send_response: bool,
) -> AgentResponse | None:
    """officeclaw/租户池请求的 cancel 路由：按 session 定位租户 agent 并走其
    ``process_message`` → ``_process_interrupt`` → adapter ``process_interrupt``。

    Returns:
        已处理的 AgentResponse；未找到持有该 session 的 agent 或租户池
        解析链路异常时返回 None（调用方回退到后续默认逻辑，不影响 cancel
        响应返回）。
    """
    from jiuwenswarm.server.runtime.tenant_agent_pool import TenantAgentPool

    try:
        pool = ctx.services.tenant_pool()
        agent_id, service_id, workspace_key = TenantAgentPool.extract_ids(request)
        agent_id, service_id = pool.resolve_control_rpc_tenant(
            request, agent_id, service_id
        )
        tenant_manager = await pool.get_agent_manager(
            agent_id, service_id, workspace_key
        )
    except Exception:
        logger.warning(
            "[AgentWebSocketServer] cancel(tenant pool): failed to resolve tenant "
            "manager session=%s channel_id=%s",
            request.session_id,
            request.channel_id,
            exc_info=True,
        )
        return None
    agent = _find_tenant_pool_agent_owning_session(tenant_manager, request.session_id)
    if agent is None:
        logger.info(
            "[AgentWebSocketServer] cancel(tenant pool): no agent owns session=%s "
            "channel_id=%s",
            request.session_id,
            request.channel_id,
        )
        return None
    logger.info(
        "[AgentWebSocketServer] cancel(tenant pool): routed to session-owned agent "
        "session=%s channel_id=%s",
        request.session_id,
        request.channel_id,
    )
    resp = await agent.process_message(request)
    if getattr(resp, "agent_ref", None) is None:
        resp.agent_ref = request.agent_ref
    if send_response:
        wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
        await ctx.sink.send_wire(wire)
    return resp


async def _handle_cancel(
    ctx: RequestContext,
    *,
    allow_create: bool = False,
    send_response: bool = True,
) -> AgentResponse:
    """处理 CHAT_CANCEL 中断请求：复用已有 agent 实例，避免创建新实例。

    cancel 请求的 params 中可能没有 mode 信息，如果走 _handle_unary 的 get_agent(mode) 路径
    会按默认 mode 创建新的 agent 实例，导致 interrupt 设置到空实例上，无法终止真正运行的 agent。
    因此 cancel 请求必须直接定位已有 agent 来处理。

    默认 allow_create=False：找不到已有 agent 时不 fallback 新建。
    原作者的 fallback 是为"缓存竞态/意外清空"异常兜底设计；但在"agent 首次初始化慢"场景下有害——
    此时目标 agent 仍在 create_instance 的 ensure_initialized 中、尚未写入缓存，get_agent_nowait
    返回 None，fallback 会新建第二个 agent，既无法取消正在初始化的第一个（它在线程里跑、cancel 停不掉
    其同步段），又叠一次阻塞、拖垮 gateway 等不到响应而 timeout。
    改动3 已让主事件循环在初始化期间保持响应（esc 能被读到），配合这里 allow_create=False 直接回
    success，gateway 拿到结果不 timeout、前端停转圈。后端那个初始化仍会在子线程跑完、随后进缓存复用，
    不影响后续任务。
    """
    request = ctx.request
    channel_id = request.channel_id or "default"

    # Team-mode short-circuit: the team run is owned by TeamManager
    # (team_manager._stream_tasks, team_helpers.py register_stream_task),
    # NOT agent_manager. agent_manager.get_agent_nowait returns None for
    # team mode (no agent registered), so the generic
    # agent.process_message -> _process_interrupt -> _process_team_interrupt
    # chain (chat.py:166, interface.py:2048/2107) is never reached and the
    # team run driver keeps streaming after a stop click (verified
    # 2026-08-24: 19:08 cancel did not stop round1; only team.session.reset
    # did at 19:20, via the same _cleanup_runtime_locals primitive).
    # Route team-mode interrupts straight to team_manager primitives,
    # mirroring _process_team_interrupt (interface.py:2124-2168) so the
    # behaviour matches the canonical (but unreachable) agent path. Non-team
    # and all agent/chat logic below is untouched.
    params = request.params if isinstance(request.params, dict) else {}
    intent = params.get("intent", "cancel")
    if is_team_params(params):
        from jiuwenswarm.agents.harness.team import get_team_manager

        team_manager = get_team_manager(channel_id)
        sid = request.session_id or "default"
        reason = f"interrupt(intent={intent}): "

        if intent == "resume":
            resp = _build_team_interrupt_response(
                request,
                intent=intent,
                success=True,
                message="团队暂停后，直接发送下一条消息即可继续。",
            )
        elif intent == "pause":
            paused = await team_manager.pause_session_runtime(sid, reason=reason)
            resp = _build_team_interrupt_response(
                request,
                intent=intent,
                success=paused,
                message="团队已暂停" if paused else "当前没有可暂停的团队任务",
            )
        elif intent == "cancel":
            try:
                cancelled = await team_manager.cancel_session_runtime(sid, reason=reason)
                message = "团队当前执行已结束" if cancelled else "当前没有可取消的团队任务"
            except Exception:
                logger.exception("[AgentWebSocketServer] team cancel failed: session_id=%s", sid)
                cancelled = False
                message = "团队停止未完成，请稍后重试"
            resp = _build_team_interrupt_response(
                request,
                intent=intent,
                success=cancelled,
                message=message,
            )
        else:
            resp = _build_team_interrupt_response(
                request,
                intent=intent,
                success=False,
                message=f"团队模式暂不支持中断意图: {intent}",
            )

        if send_response:
            wire = encode_agent_response_for_wire(resp, response_id=request.request_id)
            await ctx.sink.send_wire(wire)
        return resp

    # 1. 尝试按 params 中的 mode 查找已有 agent
    project_dir = resolve_request_project_dir(request)
    mode_param = request.params.get("mode", "")

    # 0. 租户池（officeclaw/E2A）：流式 agent 注册在 TenantAgentPool 的租户
    # AgentManager 里，不在 ctx.services.agent_manager 中；且 cancel 请求不带
    # project_dir，按缓存键查也会 miss。必须按 session 归属定位租户 agent，
    # 否则 cancel 永远到不了 adapter.process_interrupt——round 不终止、
    # interaction output lease 不释放，后续消息全部被 ACK-only 丢弃。
    if _uses_tenant_pool(request):
        tenant_resp = await _handle_tenant_pool_cancel(
            ctx, request, send_response=send_response
        )
        if tenant_resp is not None:
            return tenant_resp

    if mode_param:
        mode, sub_mode, _canonical = resolve_agent_request_mode(mode_param)
        agent_mode = "agent" if mode == "auto_harness" else mode
        agent = ctx.services.agent_manager.get_agent_nowait(
            channel_id,
            mode=agent_mode,
            project_dir=project_dir,
            sub_mode=sub_mode,
        )
    else:
        agent = None

    # 2. 如果按 mode 没找到，用 get_agent_nowait 找任何已有 agent
    if agent is None:
        agent = ctx.services.agent_manager.get_agent_nowait(channel_id, project_dir=project_dir)

    resp: AgentResponse | None = None

    if agent is None and not allow_create:
        # 找不到已有 agent 即视为"无运行中任务"。这覆盖 esc 命中 agent 首次初始化窗口的情况：
        # 目标 agent 仍在 create_instance 的 ensure_initialized 中、尚未写入缓存，
        # get_agent_nowait 返回 None。直接回 success，不 fallback 新建（见 docstring 说明）。
        logger.info(
            "[AgentWebSocketServer] cancel: no existing agent, skip create: "
            "channel_id=%s session_id=%s",
            channel_id,
            request.session_id,
        )
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "event_type": "chat.interrupt_result",
                "success": True,
                "message": "当前会话任务已终止",
            },
        )

    # 3. 仍然没找到时 fallback 到 get_agent（异常场景）
    if agent is None and resp is None:
        logger.warning(
            "[AgentWebSocketServer] cancel: 未找到已有 agent，fallback 创建: channel_id=%s",
            channel_id,
        )
        mode, sub_mode = _apply_resolved_mode_to_request(request)
        agent_mode = "agent" if mode == "auto_harness" else mode
        agent = await ctx.services.agent_manager.get_agent(
            channel_id=channel_id,
            mode=agent_mode,
            project_dir=project_dir,
            sub_mode=sub_mode,
        )

    if agent is None and resp is None:
        raise ValueError("Failed to get agent for cancel request")

    if resp is None:
        resp = await agent.process_message(request)

    if send_response:
        wire = encode_agent_response_for_wire(
            resp,
            response_id=request.request_id,
        )
        await ctx.sink.send_wire(wire)
    return resp


async def handle_chat_cancel_dispatch(ctx: RequestContext) -> None:
    """处理 chat.interrupt：按 intent 决定是否取消流式任务。"""
    request = ctx.request
    # 中断请求：根据 intent 决定是否取消流式任务
    sid = request.session_id or "default"
    params = request.params if isinstance(request.params, dict) else {}
    intent = params.get("intent", "cancel")
    cleanup_after_cancel = _is_client_disconnect_cancel_request(request)
    # 断开连接的取消按连接语义清理整个 session runtime，与执行身份无关；
    # 其余取消只要携带目标身份，就只能影响目标那次执行。
    cancel_targets = set() if cleanup_after_cancel else _cancel_target_request_ids(params)

    # 只有 cancel/supplement 才取消流式任务
    # pause/resume 不取消，因为任务仍在运行（pause 在 checkpoint 阻塞，resume 解除阻塞）
    stream_tasks: list[asyncio.Task] = []
    # 下游 _handle_cancel 的清理（team runtime / session task / adapter abort）都是
    # 会话级的，只有「存活的执行全是目标」时才允许走到它，否则会误伤同 session 的
    # 其它执行。
    allow_session_cancel = True
    if intent in ("cancel", "supplement"):
        entries = ctx.services.session_stream_tasks.get(sid, {})
        live_entries = [
            (stream_task, entry)
            for stream_task, entry in list(entries.items())
            if not stream_task.done() and not _released(stream_task)
        ]
        if cancel_targets:
            matched = [
                (stream_task, entry)
                for stream_task, entry in live_entries
                if entry.request_id in cancel_targets
            ]
            if not matched and live_entries:
                # 目标已结束、仍有其它执行在跑：只回执，绝不碰当前执行。
                logger.info(
                    "[AgentWebSocketServer] cancel: 目标执行不在运行: session_id=%s "
                    "intent=%s targets=%s active=%s",
                    sid,
                    intent,
                    sorted(cancel_targets),
                    sorted(entry.request_id for _, entry in live_entries),
                )
                response = _build_interrupt_result_response(
                    request,
                    intent=intent,
                    success=False,
                    message="目标执行已结束或不存在",
                    code="TARGET_NOT_RUNNING",
                    has_active_task=True,
                )
                await _send_dispatched_interrupt(ctx, request, intent, response)
                return
            # 无命中且登记表为空：没有可误伤的已登记执行，回落 _handle_cancel。
            # 非流式 unary、流式请求登记前的窗口都不在表里，只凭表判定
            # 「目标不在运行」会让它们再也停不下来。
            if not matched:
                logger.info(
                    "[AgentWebSocketServer] cancel: 目标未登记为流任务，按会话级语义执行: "
                    "session_id=%s intent=%s targets=%s",
                    sid,
                    intent,
                    sorted(cancel_targets),
                )
            allow_session_cancel = len(matched) == len(live_entries)
        else:
            matched = live_entries
        for stream_task, entry in matched:
            logger.info(
                "[AgentWebSocketServer] cancel: 终止 session 流式任务: session_id=%s "
                "intent=%s request_id=%s targets=%s",
                sid,
                intent,
                entry.request_id,
                sorted(cancel_targets) if cancel_targets else "-",
            )
            entry.stop_event.set()
            _cancel_stream(stream_task, sid)
            stream_tasks.append(stream_task)

    cancel_response: AgentResponse | None = None
    pending: set[asyncio.Task] = set()
    try:
        if allow_session_cancel:
            # 专门处理 cancel，复用已有 agent（不再 fallthrough 到 _handle_unary）
            # allow_create=False：找不到已有 agent 时不 fallback 新建（见 _handle_cancel docstring）。
            cancel_response = await _handle_cancel(
                ctx,
                allow_create=False,
                send_response=False,
            )
        else:
            # 只取消了命中目标的执行；同 session 仍有非目标的存活执行，
            # 不能做会话级清理，直接回执目标已取消。带 TARGET_CANCEL_PARTIAL
            # 让调用方知道这不是会话级取消（team/adapter 层 round 不在此中断）。
            cancel_response = _build_interrupt_result_response(
                request,
                intent=intent,
                success=True,
                message="目标执行已取消，同会话仍有其它执行",
                code="TARGET_CANCEL_PARTIAL",
                has_active_task=True,
            )
    finally:
        if stream_tasks:
            done, pending = await asyncio.wait(stream_tasks, timeout=_STREAM_CANCEL_WAIT_SECONDS)
            for task in done:
                result = None if task.cancelled() else task.exception()
                if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
                    logger.warning(
                        "[AgentWebSocketServer] cancel: stream task cleanup failed: "
                        "session_id=%s intent=%s error=%s",
                        sid,
                        intent,
                        result,
                    )
        if pending and cleanup_after_cancel and intent in ("cancel", "supplement"):
            _defer_disconnect_cleanup(ctx, request, pending, sid)
        if pending and cancel_response is not None:
            original = cancel_response.payload if isinstance(cancel_response.payload, dict) else {}
            cancel_response.ok = False
            cancel_response.payload = {
                **original,
                **({"original_code": original["code"]} if original.get("code") else {}),
                **({"original_message": original["message"]} if original.get("message") else {}),
                "event_type": "chat.interrupt_result", "intent": intent,
                "success": False, "code": "CANCEL_CLEANUP_PENDING",
                "message": "取消已请求，旧执行仍在清理，尚未确认停止", "has_active_task": True,
            }
        if not pending and cleanup_after_cancel and intent in ("cancel", "supplement"):
            cleanup_succeeded = (
                await _cleanup_client_disconnect_session_runtime(ctx, request)
            )
            if cancel_response is not None:
                if not cleanup_succeeded:
                    cancel_response.ok = False
                    cancel_response.payload = {
                        "event_type": "chat.interrupt_result",
                        "success": False,
                        "error": "session runtime cleanup failed",
                    }
        if cancel_response is not None:
            await _send_dispatched_interrupt(ctx, request, intent, cancel_response)


#: 按 session 串行化自动建队。弱引用持有，一次性会话不累积进程级状态。


def _apply_open_library_on_generated_entity(team_name: str) -> dict[str, Any] | None:
    """Clear agents.*.skills on a freshly generated entity (Swarm path only).

    Returns the cleared snapshot so callers can freeze it on the session and
    avoid live-template reconcile restoring preset whitelists.
    """
    from jiuwenswarm.server.runtime.swarm_skill_session import clear_member_skill_allow_lists
    from jiuwenswarm.server.runtime.team_entity_store import get_team_entity_store

    entity_store = get_team_entity_store()
    entity = entity_store.get(team_name)
    if entity is None or not isinstance(entity.template_snapshot, dict):
        return None
    snapshot = dict(entity.template_snapshot)
    clear_member_skill_allow_lists(snapshot)
    entity_store.write(
        team_name=entity.team_name,
        template_id=entity.template_id,
        template_snapshot=snapshot,
        created_at=entity.created_at,
    )
    return snapshot


def _backfill_bound_team_owner(
    session_id: str, *, team_name: str, user_id: str, sessions_root: Path,
) -> None:
    from jiuwenswarm.server.runtime.session.session_metadata import backfill_team_session_user_id

    try:
        with shared_team_memory_lifecycle(team_name, exclusive=True):
            backfill_team_session_user_id(
                session_id, team_name=team_name, user_id=user_id, sessions_root=sessions_root,
            )
    except (OSError, ValueError, TeamMemoryLifecycleError):
        logger.warning(
            "[AgentWebSocketServer] failed to backfill team session owner: session_id=%s",
            session_id,
            exc_info=True,
        )


# chat.send 的自动 team 绑定 + Swarm Skill 会话策略（需求 v2）
async def _ensure_auto_team_binding_for_chat(ctx, request: AgentRequest) -> Any | None:
    """Ensure team binding before team chat; enforce Swarm XOR / open-library SOP.

    - Bound team + Swarm → reject (does not write visibility for ordinary skills).
    - Unbound + Swarm → idempotent generated bind, empty allow, Leader SOP hint.
    - Unbound without Swarm → existing Office/dev-stable generated auto-bind.
    """
    if request.req_method not in (ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME):
        return None

    params = request.params if isinstance(request.params, dict) else {}
    if not isinstance(request.params, dict):
        request.params = params
    session_id = str(request.session_id or params.get("session_id") or "").strip()
    if not session_id:
        return None

    from jiuwenswarm.agents.harness.team.team_manager import TeamManager
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_metadata,
        update_session_metadata,
    )
    from jiuwenswarm.server.runtime.swarm_skill_session import (
        TEAM_ORIGIN_SESSION_GENERATED,
        assert_chat_swarm_skill_policy,
        inject_swarm_sop_into_params,
        parse_request_skill_ids,
    )

    sessions_root = _sessions_dir_for_request(request)
    metadata = get_session_metadata(
        session_id,
        cache_bust=True,
        sessions_root=sessions_root,
    )
    raw_mode = params.get("mode")
    effective_mode = (
        raw_mode
        if isinstance(raw_mode, str) and raw_mode.strip()
        else metadata.get("mode")
    )
    _, _, canonical_mode = resolve_agent_request_mode(effective_mode)
    if not _is_team_metadata_mode({"mode": canonical_mode}):
        return None

    # XOR / routing identity comes from session metadata only. Client-supplied
    # params.team_name must not bypass bound-team Swarm rejection or resume
    # entity checks by pretending a different team is already bound.
    metadata_team_name = str(metadata.get("team_name") or "").strip()
    params_team_name = str(params.get("team_name") or "").strip()
    if (
        metadata_team_name
        and params_team_name
        and params_team_name != metadata_team_name
    ):
        logger.warning(
            "[AgentWebSocketServer] chat team_name mismatch; using metadata: "
            "session_id=%s params=%s metadata=%s",
            session_id,
            params_team_name,
            metadata_team_name,
        )
    existing_team_name = metadata_team_name
    skill_ids = parse_request_skill_ids(params)
    swarm_ids, _ordinary_ids = assert_chat_swarm_skill_policy(
        session_id=session_id,
        team_name=existing_team_name,
        skill_ids=skill_ids,
        metadata=metadata,
    )

    if request.channel_id == "officeclaw" and not existing_team_name:
        from jiuwenswarm.server.handlers.team import _restore_officeclaw_team_session

        async with _session_team_binding_lock(session_id):
            metadata = get_session_metadata(session_id, cache_bust=True, sessions_root=sessions_root)
            existing_team_name = str(metadata.get("team_name") or "").strip()
            if not existing_team_name:
                restored = _restore_officeclaw_team_session(
                    request, session_id=session_id, sessions_root=sessions_root, skill_ids=skill_ids,
                )
                if restored is not None:
                    metadata = restored
                    existing_team_name = str(metadata["team_name"])
            if existing_team_name:
                params["team_name"] = existing_team_name
                template_id = str(metadata.get("team_template_id") or "").strip()
                if template_id:
                    params["team_template_id"] = template_id
            # Restoration must not bypass bound-team XOR / continuation policy.
            swarm_ids, _ordinary_ids = assert_chat_swarm_skill_policy(
                session_id=session_id, team_name=existing_team_name,
                skill_ids=skill_ids, metadata=metadata,
            )

    user_id = _request_user_id(request)
    if existing_team_name and user_id and not str(metadata.get("user_id") or "").strip():
        await asyncio.to_thread(
            _backfill_bound_team_owner,
            session_id,
            team_name=existing_team_name,
            user_id=user_id,
            sessions_root=sessions_root,
        )

    # Resume continues an existing runtime; policy above still applies.
    if request.req_method != ReqMethod.CHAT_SEND:
        if existing_team_name:
            params["team_name"] = existing_team_name
            template_id = str(metadata.get("team_template_id") or "").strip()
            if template_id:
                params.setdefault("team_template_id", template_id)
        return existing_team_name or None

    if existing_team_name:
        # Bound path: ordinary skills are carried only — never mutate visibility.
        params["team_name"] = existing_team_name
        template_id = str(metadata.get("team_template_id") or "").strip()
        if template_id:
            params.setdefault("team_template_id", template_id)
        # Same-skill Swarm continuation: keep Leader SOP on later turns too.
        if swarm_ids:
            inject_swarm_sop_into_params(params, swarm_ids[0])
        return existing_team_name

    # Capture user text BEFORE SOP inject so titles / generated-team names stay clean.
    query = _request_query_text(request)
    if not query and not swarm_ids:
        return None
    if not query:
        query = f"Follow Swarm Skill {swarm_ids[0]}"

    if swarm_ids:
        inject_swarm_sop_into_params(params, swarm_ids[0])

    async with _session_team_binding_lock(session_id), AsyncExitStack() as lifecycle:
        metadata = get_session_metadata(
            session_id,
            cache_bust=True,
            sessions_root=sessions_root,
        )
        existing_team_name = str(metadata.get("team_name") or "").strip()
        if existing_team_name:
            # Idempotent reuse — do not create another generated binding.
            assert_chat_swarm_skill_policy(
                session_id=session_id,
                team_name=existing_team_name,
                skill_ids=skill_ids,
                metadata=metadata,
            )
            params["team_name"] = existing_team_name
            template_id = str(metadata.get("team_template_id") or "").strip()
            if template_id:
                params.setdefault("team_template_id", template_id)
            if swarm_ids:
                inject_swarm_sop_into_params(params, swarm_ids[0])
            return existing_team_name

        from jiuwenswarm.server.runtime.team_binding_store import (
            TeamSessionBindingError,
            get_team_binding_store,
        )
        from jiuwenswarm.server.runtime.team_entity_store import get_team_entity_store

        binding, _template = await _create_generated_team_binding(
            description=query,
            config_base=_effective_config_for_request(request),
        )
        binding_store = get_team_binding_store()
        entity_store = get_team_entity_store()
        try:
            lifecycle.enter_context(shared_team_memory_lifecycle(binding.team_name, exclusive=True))
        except TeamMemoryLifecycleError as exc:
            raise TeamSessionBindingError(
                str(exc), code="CONFLICT", reason="TEAM_SESSION_BINDING_BUSY",
            ) from exc
        current_binding = binding_store.get(binding.team_name)
        if current_binding is None or current_binding.created_at != binding.created_at:
            raise TeamSessionBindingError(
                "The generated team changed before binding. Retry the request.",
                code="CONFLICT", reason="TEAM_SESSION_BINDING_CONFLICT",
            )
        try:
            open_library_snapshot: dict[str, Any] | None = None
            # Only Swarm open-library path is session_generated / temporary.
            # Plain Office auto-bind stays sticky across restarts (baseline).
            is_swarm_generated = bool(swarm_ids)
            if is_swarm_generated:
                open_library_snapshot = _apply_open_library_on_generated_entity(
                    binding.team_name
                )
            binding = binding_store.bind_session(
                team_name=binding.team_name,
                session_id=session_id,
            )
            update_session_metadata(
                session_id=session_id,
                user_id=_request_user_id(request),
                channel_id=request.channel_id or None,
                user_content=query,
                mode=canonical_mode,
                team_name=binding.team_name,
                runtime_team_name=TeamManager.build_session_scoped_team_name(
                    binding.team_name,
                    session_id,
                ),
                team_template_id=binding.template_id,
                team_template_snapshot=open_library_snapshot,
                temporary_team_session=is_swarm_generated,
                team_lifecycle="temporary" if is_swarm_generated else "",
                team_origin=(
                    TEAM_ORIGIN_SESSION_GENERATED if is_swarm_generated else ""
                ),
                skill_id=swarm_ids[0] if swarm_ids else "",
                team_cold_reopen_required=False,
                touch_last_message_at=False,
                sync_write=True,
                sessions_root=sessions_root,
            )
        except Exception:
            cleanup_errors: list[str] = []
            cleanup_steps = (
                lambda: binding_store.unbind_session(
                    team_name=binding.team_name,
                    session_id=session_id,
                ),
                lambda: binding_store.delete(binding.team_name),
                lambda: entity_store.delete_team_directory(binding.team_name),
            )
            for cleanup_step in cleanup_steps:
                try:
                    cleanup_step()
                except Exception as cleanup_exc:  # noqa: BLE001
                    cleanup_errors.append(str(cleanup_exc))
            if cleanup_errors:
                logger.warning(
                    "[AgentWebSocketServer] auto team binding rollback incomplete: "
                    "session_id=%s team_name=%s errors=%s",
                    session_id,
                    binding.team_name,
                    cleanup_errors,
                )
            raise

        params["team_name"] = binding.team_name
        params["team_template_id"] = binding.template_id
        request.metadata = dict(request.metadata or {})
        request.metadata["team_name"] = binding.team_name
        request.metadata["team_template_id"] = binding.template_id
        if swarm_ids:
            request.metadata["skill_id"] = swarm_ids[0]
        logger.info(
            "[AgentWebSocketServer] auto-created and bound team before chat: "
            "session_id=%s team_name=%s template_id=%s swarm=%s",
            session_id,
            binding.team_name,
            binding.template_id,
            swarm_ids[0] if swarm_ids else "",
        )
        return binding




