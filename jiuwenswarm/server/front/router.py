# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Method router: control-plane services vs execution admission."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.control.health_service import handle_readiness
from jiuwenswarm.server.control.methods import (
    ALL_CONTROL_METHODS,
    CONTROL_CONFIG_METHODS,
    CONTROL_HEALTH_METHODS,
    CONTROL_HISTORY_METHODS,
    CONTROL_PROJECT_METHODS,
    CONTROL_SESSION_METHODS,
)
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.front.protocol import encode_chunk, encode_response
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.control.responses import build_error_response
from jiuwenswarm.server.ws_send import send_wire_payload

logger = logging.getLogger(__name__)

CONTROL_METHODS = ALL_CONTROL_METHODS
# The TUI has its own config contract (schema plus TUI-only switches) that only
# the execution plane can build; the control plane answers with the Web panel.
_TUI_CHANNEL_ID = "tui"
_TUI_EXECUTION_PLANE_METHODS = frozenset({ReqMethod.CONFIG_GET.value})
# 会话状态帧回放只服务于「客户端重新回到会话」：这类查询由用户界面在
# 切换/刷新页面时发起，channel 为 web。Gateway 自身为每个非 web 入站轮次
# 读取会话模型（登录提示判定）也会发同一个方法，channel 为 gateway；
# 视频任务内部读元数据为 video_tool。二者都是例行查询，不是恢复查询，
# 若一并回放，会把该会话窗口里已经结束的 request 状态帧反复重推给渠道，
# 追加型 IM 渠道（每个状态帧渲染成一条消息）会因此重复出气泡。
_REPLAY_CHANNEL_IDS = frozenset({"web"})


_HANDLE_SESSION = None
_HANDLE_PROJECT = None
_HANDLE_CONFIG = None
_HANDLE_HISTORY = None
_LOAD_HISTORY_QUERY = None
_LOAD_HISTORY_TODO_SNAPSHOT = None
_LOAD_HISTORY_SESSION_USAGE = None
_STREAM_HISTORY_RECORDS = None
_INVALID_HISTORY_CURSOR = None
_HISTORY_SNAPSHOT_CHANGED = None
_HISTORY_REPLAY_ERROR = None


def _load_session_service() -> None:
    global _HANDLE_SESSION
    if _HANDLE_SESSION is not None:
        return
    from jiuwenswarm.server.control.session_service import handle_session_request

    _HANDLE_SESSION = handle_session_request


def _load_project_service() -> None:
    global _HANDLE_PROJECT
    if _HANDLE_PROJECT is not None:
        return
    from jiuwenswarm.server.control.project_service import handle_project_request

    _HANDLE_PROJECT = handle_project_request


def _prepare_project_service() -> None:
    _load_project_service()
    from jiuwenswarm.server.control.project_service import start_background_build

    start_background_build()


def _load_config_service() -> None:
    global _HANDLE_CONFIG
    if _HANDLE_CONFIG is not None:
        return
    from jiuwenswarm.server.control.config_service import handle_config_request

    _HANDLE_CONFIG = handle_config_request


def _prepare_config_service() -> None:
    """Prepare the existing config read path without retaining a stale snapshot."""
    _load_config_service()
    from jiuwenswarm.server.control.config_service import _get_panel_shared

    _get_panel_shared()


def _load_history_service() -> None:
    global _HANDLE_HISTORY, _LOAD_HISTORY_QUERY, _LOAD_HISTORY_TODO_SNAPSHOT
    global _LOAD_HISTORY_SESSION_USAGE
    global _STREAM_HISTORY_RECORDS, _INVALID_HISTORY_CURSOR, _HISTORY_SNAPSHOT_CHANGED
    global _HISTORY_REPLAY_ERROR
    if _HANDLE_HISTORY is not None:
        return
    from jiuwenswarm.server.control.history_service import (
        HistorySnapshotChanged,
        HistoryReplayError,
        InvalidHistoryCursor,
        handle_history_request,
        load_history_query,
        load_history_session_usage,
        load_history_todo_snapshot,
        stream_history_records,
    )

    _LOAD_HISTORY_QUERY = load_history_query
    _LOAD_HISTORY_TODO_SNAPSHOT = load_history_todo_snapshot
    _LOAD_HISTORY_SESSION_USAGE = load_history_session_usage
    _STREAM_HISTORY_RECORDS = stream_history_records
    _INVALID_HISTORY_CURSOR = InvalidHistoryCursor
    _HISTORY_SNAPSHOT_CHANGED = HistorySnapshotChanged
    _HISTORY_REPLAY_ERROR = HistoryReplayError
    _HANDLE_HISTORY = handle_history_request


def _load_control_services() -> None:
    """Load all Control Service handlers. Prefer per-type loaders at dispatch."""
    _load_config_service()
    _load_session_service()
    _load_project_service()
    _load_history_service()


def is_control_method(request: AgentRequest) -> bool:
    method = request.req_method.value if request.req_method is not None else ""
    if request.channel_id == _TUI_CHANNEL_ID and method in _TUI_EXECUTION_PLANE_METHODS:
        return False
    return method in ALL_CONTROL_METHODS


class MethodRouter:
    def __init__(
        self,
        readiness: Readiness,
        admission: ExecutionAdmission,
        *,
        forwarder: EventForwarder | None = None,
    ) -> None:
        self._readiness = readiness
        self._admission = admission
        self._forwarder = forwarder
        self._active_controls = 0
        self._control_warmup: asyncio.Task | None = None

    def start_control_warmup(self) -> None:
        if self._control_warmup is None:
            self._control_warmup = asyncio.create_task(
                self._warm_control_services(), name="front-control-preparation")

    async def _warm_control_services(self) -> None:
        # Give an already queued connection/request priority over background imports.
        await asyncio.sleep(0)
        for loader in (_prepare_config_service, _load_session_service,
                       _prepare_project_service, _load_history_service):
            while self._active_controls:
                await asyncio.sleep(0.01)
            began = time.monotonic()
            task = asyncio.create_task(asyncio.to_thread(loader))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await asyncio.shield(task)
                raise
            except Exception:  # noqa: BLE001 - first use retains its normal error path
                logger.warning("[Front] optional control preparation failed", exc_info=True)
            logger.info("[Front] preparation stage=%s duration_ms=%.3f",
                        loader.__name__, (time.monotonic() - began) * 1000)
            await asyncio.sleep(0)

    async def close_control_warmup(self) -> None:
        task, self._control_warmup = self._control_warmup, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def dispatch(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: Any,
    ) -> None:
        if request.channel_id == "acp":
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant
            from jiuwenswarm.server.handlers.acp_session import resolve_native_acp_request

            with bind_control_tenant(request):
                request = await asyncio.to_thread(resolve_native_acp_request, request)
        route = "control" if is_control_method(request) else "execution"
        started = time.monotonic()
        outcome = "returned"
        logger.info(
            "[Front] request_routed request_id=%s session_id=%s channel_id=%s method=%s "
            "connection_id=%s target=%s",
            request.request_id, request.session_id, request.channel_id,
            request.req_method.value if request.req_method else "", id(ws), route,
        )
        try:
            await self._dispatch(ws, request, send_lock)
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as exc:
            outcome = "failed"
            logger.warning("[Front] request_failed request_id=%s session_id=%s target=%s error_type=%s",
                           request.request_id, request.session_id, route, type(exc).__name__)
            raise
        finally:
            logger.info(
                "[Front] request_returned request_id=%s session_id=%s target=%s outcome=%s duration_ms=%.3f",
                request.request_id, request.session_id, route, outcome, (time.monotonic() - started) * 1000,
            )

    async def _dispatch(self, ws: Any, request: AgentRequest, send_lock: Any) -> None:
        if is_control_method(request):
            self._active_controls += 1
            try:
                if request.req_method == ReqMethod.HEALTH_CHECK_GET_CONF:
                    await self._dispatch_health(ws, request, send_lock)
                elif (request.req_method == ReqMethod.HISTORY_GET and request.is_stream
                      and "artifact_sha256" not in (request.params or {})):
                    await self._dispatch_history_stream(ws, request, send_lock)
                else:
                    await self._dispatch_control(ws, request, send_lock)
            finally:
                self._active_controls -= 1
            return
        await self._admission.dispatch(ws, request, send_lock)

    async def _dispatch_health(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: Any,
    ) -> None:
        response = handle_readiness(request, self._readiness)
        wire = encode_response(response, response_id=request.request_id)
        await self._send(ws, send_lock, wire)

    async def _dispatch_control(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: Any,
    ) -> None:
        method = request.req_method.value if request.req_method is not None else ""
        # Control-plane reads (session.list / history.get / …) must use the same
        # tenant workspace as chat.send. Front never calls dispatch_parsed_request.
        from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

        metadata_recovery_pending = False
        try:
            with bind_control_tenant(request):
                await self._wait_for_failure_history(request)
                if method in CONTROL_SESSION_METHODS:
                    if _HANDLE_SESSION is None:
                        await asyncio.to_thread(_load_session_service)
                    response = await _HANDLE_SESSION(request)
                    if request.req_method == ReqMethod.SESSION_GET_METADATA and response.ok:
                        stored_processing = response.payload.get("is_processing")
                        stored_status = response.payload.get("status")
                        backend = self._admission.backend
                        snapshot_getter = getattr(backend, "get_runtime_snapshot", None)
                        snapshot = await snapshot_getter(request) if callable(snapshot_getter) else None
                        snapshot = snapshot if isinstance(snapshot, dict) else {
                            "recovery_pending": True, "recovery_reason": "worker_unavailable",
                        }
                        from jiuwenswarm.server.execution_state import SessionExecutionStateStore

                        session_id = str((request.params or {}).get("session_id") or request.session_id or "")
                        state_store = SessionExecutionStateStore()
                        projection = None
                        foreign_unfinished = False
                        try:
                            projection, foreign_unfinished = await asyncio.to_thread(
                                state_store.get_with_owner_check,
                                session_id, snapshot.get("worker_instance"),
                            )
                        except Exception:  # noqa: BLE001
                            logger.exception("[Front] execution state read failed session_id=%s", session_id)
                            snapshot = {**snapshot, "recovery_pending": True,
                                        "recovery_reason": "state_unavailable"}
                        snapshot_revision = snapshot.get("revision")
                        if isinstance(snapshot_revision, int) and (
                                projection is None or snapshot_revision > projection.revision):
                            snapshot = {**snapshot, "recovery_pending": True,
                                        "recovery_reason": "state_revision_unavailable"}
                        if (projection is not None and projection.revision >= (
                                snapshot_revision if isinstance(snapshot_revision, int) else 0)):
                            snapshot = {**snapshot, "is_processing": projection.is_processing,
                                        "revision": projection.revision,
                                        "has_unfinished": projection.has_unfinished,
                                        "execution_id": projection.execution_id,
                                        "execution_state": projection.state,
                                        "execution_reason": projection.reason}
                            if (snapshot.get("recovery_pending") is True and not projection.has_unfinished
                                    and projection.state in {"succeeded", "failed", "cancelled", "interrupted"}):
                                snapshot["recovery_pending"] = False
                                snapshot["history_required"] = True
                        can_resume = projection is not None and projection.state in (
                            "waiting_for_control", "interrupted",
                        )
                        worker_ready = bool(snapshot.get("worker_instance")) and not snapshot.get("recovery_pending")
                        if request.channel_id == "web" and can_resume and worker_ready:
                            from jiuwenswarm.enterprise.edition import is_enterprise
                            from jiuwenswarm.server.web_approval import restore_snapshot

                            if is_enterprise() and await asyncio.to_thread(
                                restore_snapshot, session_id, snapshot, request,
                            ):
                                foreign_unfinished = False
                        if foreign_unfinished:
                            snapshot = {**snapshot, "recovery_pending": True,
                                        "recovery_reason": "previous_worker_unresolved"}
                        if not isinstance(snapshot.get("is_processing"), bool):
                            snapshot = {**snapshot, "recovery_pending": True,
                                        "recovery_reason": snapshot.get("recovery_reason") or "state_unavailable"}
                        if session_id:
                            from jiuwenswarm.server.runtime.session.lifecycle import LifecycleError
                            from jiuwenswarm.server.runtime.team_recovery import snapshot as recovery_snapshot

                            try:
                                team_recovery = await asyncio.to_thread(recovery_snapshot, session_id)
                            except (LifecycleError, OSError, ValueError):
                                logger.warning(
                                    "[Front] metadata team recovery state unavailable session_id=%s",
                                    session_id, exc_info=True,
                                )
                            else:
                                if team_recovery:
                                    snapshot = {**snapshot, "team_recovery": team_recovery}
                        response.payload = {**response.payload, "runtime": snapshot}
                        if snapshot.get("recovery_pending") is True:
                            # Metadata contains session facts, not a
                            # reliable execution result after IPC loss.
                            response.payload.pop("is_processing", None)
                            response.payload.pop("status", None)
                        else:
                            response.payload["is_processing"] = snapshot["is_processing"]
                            response.payload["status"] = "processing" if snapshot["is_processing"] else "idle"
                        runtime = response.payload.get("runtime") or {}
                        logger.info(
                            "[Front] metadata_response session_id=%s request_id=%s channel_id=%s "
                            "stored_processing=%s stored_status=%s runtime_processing=%s "
                            "worker_instance=%s cursor=%s recovery_pending=%s owner_stopped=%s "
                            "result_processing=%s result_status=%s",
                            (request.params or {}).get("session_id") or request.session_id,
                            request.request_id, request.channel_id, stored_processing, stored_status,
                            runtime.get("is_processing"), runtime.get("worker_instance"), runtime.get("cursor"),
                            runtime.get("recovery_pending"), response.payload.get("organization_owner_stopped"),
                            response.payload.get("is_processing"), response.payload.get("status"),
                        )
                        metadata_recovery_pending = snapshot.get("recovery_pending") is True
                elif method in CONTROL_PROJECT_METHODS:
                    if _HANDLE_PROJECT is None:
                        await asyncio.to_thread(_load_project_service)
                    response = await _HANDLE_PROJECT(request)
                elif method in CONTROL_CONFIG_METHODS:
                    if _HANDLE_CONFIG is None:
                        await asyncio.to_thread(_load_config_service)
                    response = await _HANDLE_CONFIG(request)
                elif method in CONTROL_HISTORY_METHODS:
                    if _HANDLE_HISTORY is None:
                        await asyncio.to_thread(_load_history_service)
                    response = await _HANDLE_HISTORY(request)
                elif method in CONTROL_HEALTH_METHODS:
                    response = handle_readiness(request, self._readiness)
                else:
                    response = build_error_response(
                        request, f"unsupported control method: {method}", code="BAD_REQUEST"
                    )
        except Exception as exc:  # noqa: BLE001
            logger.exception("[Front] control dispatch failed: method=%s", method)
            response = build_error_response(request, str(exc), code="INTERNAL_ERROR")
        wire = encode_response(response, response_id=request.request_id)
        await self._send(ws, send_lock, wire)
        if request.req_method == ReqMethod.SESSION_GET_METADATA and response.ok:
            # Front 自产帧回放窗口：恢复查询是统一回放触发点。响应已携带
            # 权威投影；回放窗口帧补齐投递失败期间丢失的自产帧，客户端
            # revision 单调门保证幂等。recovery_pending 期间不回放：快照
            # 语义是「当前状态不可信」，回放旧状态帧与之矛盾；待快照
            # 确定后的下一次查询自然补齐。
            # 只有 UI 侧的恢复查询才回放：channel 已在请求上，例行内部读取
            # （gateway 读模型、video_tool 读任务元数据）不是重连信号，见
            # _REPLAY_CHANNEL_IDS。
            session_id = str(
                (request.params or {}).get("session_id") or request.session_id or ""
            )
            if (
                session_id
                and not metadata_recovery_pending
                and request.channel_id in _REPLAY_CHANNEL_IDS
            ):
                replay = getattr(self._admission, "replay_committed_state", None)
                if callable(replay):
                    await replay(ws, send_lock, session_id)

    async def _wait_for_failure_history(self, request: AgentRequest) -> None:
        backend = getattr(self._admission, "backend", None)
        waiter = getattr(backend, "wait_for_failure_history", None)
        if callable(waiter):
            await waiter(request)

    async def _dispatch_history_stream(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: Any,
    ) -> None:
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
        from jiuwenswarm.enterprise.tenant.tenant_identity import (
            extract_tenant_key,
            extract_triple,
        )

        if _HANDLE_HISTORY is None:
            await asyncio.to_thread(_load_history_service)
        params = request.params if isinstance(request.params, dict) else {}
        session_id = params.get("session_id")
        page_idx = params.get("page_idx")
        # Query-string transports may keep an empty cursor key; it means "first
        # page", matching the execution-plane handler in server/handlers/session.py.
        # A limit-only request without page_idx is also a first-page request.
        cursor = params.get("cursor")
        empty_cursor = isinstance(cursor, str) and not cursor.strip()
        limit_only_first_page = (
            "cursor" not in params and "limit" in params and page_idx is None
        )
        if empty_cursor or limit_only_first_page:
            params = {**params, "cursor": None}
        cursor_protocol = "cursor" in params
        request_cursor = params.get("cursor")
        subagent_id = params.get("subagent_id")
        # Re-bind inside worker threads: control plane never hits Runtime bind.
        tenant_key = extract_tenant_key(request)
        group_id, bot_id, user_id = extract_triple(request)

        def _load_history_page():
            with TenantContext.scoped(
                tenant_key, group_id=group_id, bot_id=bot_id, user_id=user_id
            ):
                return _LOAD_HISTORY_QUERY(params)

        try:
            await self._wait_for_failure_history(request)
            data = await asyncio.to_thread(_load_history_page)
        except (_INVALID_HISTORY_CURSOR, _HISTORY_SNAPSHOT_CHANGED, _HISTORY_REPLAY_ERROR) as exc:
            error_code = (
                exc.code if isinstance(exc, _HISTORY_REPLAY_ERROR) else (
                    "HISTORY_SNAPSHOT_CHANGED"
                    if isinstance(exc, _HISTORY_SNAPSHOT_CHANGED)
                    else "INVALID_HISTORY_CURSOR"
                )
            )
            err = AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "history.message",
                    "status": "error",
                    "error": str(exc),
                    "code": error_code,
                    "session_id": str(session_id or ""),
                    "subagent_id": str(subagent_id or ""),
                    "cursor": request_cursor,
                },
                is_complete=True,
            )
            wire = encode_chunk(err, response_id=request.request_id, sequence=0)
            await self._send(ws, send_lock, wire)
            return
        if data is None:
            err = AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={
                    "event_type": "chat.error",
                    "error": "invalid page_idx or session history not found",
                },
                is_complete=True,
            )
            wire = encode_chunk(err, response_id=request.request_id, sequence=0)
            await self._send(ws, send_lock, wire)
            return
        messages = data.get("messages", [])
        total_pages = data.get("total_pages")
        page = data.get("page_idx")
        next_cursor = data.get("next_cursor")
        has_more = data.get("has_more")
        snapshot_id = data.get("snapshot_id")
        snapshot_end = data.get("snapshot_end")
        logger.info(
            "[Front] history_response session_id=%s request_id=%s channel_id=%s "
            "cursor=%s next_cursor=%s has_more=%s snapshot_id=%s snapshot_end=%s records=%s",
            session_id, request.request_id, request.channel_id, request_cursor, next_cursor,
            has_more, snapshot_id, snapshot_end, len(data.get("messages", [])),
        )
        response_subagent_id = data.get("subagent_id")
        use_split = request.channel_id == "web"
        sequence = 0
        if isinstance(messages, list):
            for chunk_record in _STREAM_HISTORY_RECORDS(messages, use_split=use_split):
                chunk = AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={
                        "event_type": "history.message",
                        "message": chunk_record,
                        "session_id": str(session_id or ""),
                        "subagent_id": str(response_subagent_id or subagent_id or ""),
                        "total_pages": total_pages,
                        "page_idx": page,
                        "cursor": request_cursor if cursor_protocol else None,
                        "next_cursor": next_cursor,
                        "has_more": has_more,
                        "snapshot_id": snapshot_id,
                        "snapshot_end": snapshot_end,
                    },
                    is_complete=False,
                )
                wire = encode_chunk(
                    chunk, response_id=request.request_id, sequence=sequence
                )
                sequence += 1
                sent = await self._send(ws, send_lock, wire)
                if not sent:
                    logger.warning(
                        "[Front] history stream stopped after oversized chunk: "
                        "request_id=%s sequence=%s",
                        request.request_id,
                        sequence,
                    )
                    return
        next_seq = sequence
        is_initial_history_batch = (
            cursor_protocol and request_cursor is None
        ) or (not cursor_protocol and page_idx == 1)
        if is_initial_history_batch and isinstance(session_id, str) and session_id.strip():
            # The todo snapshot is best-effort extra data that lazily imports
            # OpenJiuwen, whose import can raise in sandboxes with unwritable
            # log dirs. It must never suppress the trailing done frame -- the
            # frontend only exits the "loading history" state on done.
            sid = session_id.strip()

            def _load_todos():
                with TenantContext.scoped(
                    tenant_key, group_id=group_id, bot_id=bot_id, user_id=user_id
                ):
                    return _LOAD_HISTORY_TODO_SNAPSHOT(sid)

            try:
                todos = await asyncio.to_thread(_load_todos)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[Front] history todo snapshot unavailable: "
                    "request_id=%s session_id=%s",
                    request.request_id,
                    session_id.strip(),
                    exc_info=True,
                )
                todos = None
            if todos is not None:
                todo_chunk = AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={
                        "event_type": "todo.updated",
                        "todos": todos,
                        "session_id": session_id.strip(),
                    },
                    is_complete=False,
                )
                wire_todo = encode_chunk(
                    todo_chunk, response_id=request.request_id, sequence=next_seq
                )
                sent_todo = await self._send(ws, send_lock, wire_todo)
                if not sent_todo:
                    logger.warning(
                        "[Front] history todo.updated snapshot send failed: "
                        "request_id=%s session_id=%s seq=%s todo_count=%s",
                        request.request_id,
                        session_id.strip(),
                        next_seq,
                        len(todos),
                    )
            next_seq += 1
        session_usage = None
        if not subagent_id and isinstance(session_id, str) and session_id.strip():
            try:
                session_usage = await asyncio.to_thread(
                    _LOAD_HISTORY_SESSION_USAGE, session_id.strip()
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[Front] history session usage unavailable: "
                    "request_id=%s session_id=%s",
                    request.request_id,
                    session_id.strip(),
                    exc_info=True,
                )
                session_usage = None
        done = AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload={
                "event_type": "history.message",
                "status": "done",
                "session_id": str(session_id or ""),
                "subagent_id": str(response_subagent_id or subagent_id or ""),
                "total_pages": total_pages,
                "page_idx": page,
                "cursor": request_cursor if cursor_protocol else None,
                "next_cursor": next_cursor,
                "has_more": has_more,
                "snapshot_id": snapshot_id,
                "snapshot_end": snapshot_end,
                **({"session_usage": session_usage} if session_usage is not None else {}),
            },
            is_complete=True,
        )
        wire = encode_chunk(done, response_id=request.request_id, sequence=next_seq)
        await self._send(ws, send_lock, wire)

    async def _send(self, ws: Any, send_lock: Any, payload: dict[str, Any]) -> bool:
        if self._forwarder is not None:
            return await self._forwarder.send(payload, ws=ws, send_lock=send_lock)
        async with send_lock:
            return await send_wire_payload(ws, payload)
