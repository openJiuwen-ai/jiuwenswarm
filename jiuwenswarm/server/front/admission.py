# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded queue for execution requests while Runtime is warming."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.execution_state import (
    SessionExecutionStateStore, SessionStateProjection, is_session_work_request,
)
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.front.protocol import encode_response, runtime_warming_frame
from jiuwenswarm.server.front.request_registry import DuplicateRequestError, RequestRegistry, TrackedRequest
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState
from jiuwenswarm.server.ws_send import send_wire_payload

logger = logging.getLogger(__name__)

_DEFAULT_QUEUE_LIMIT = 32
_DEFAULT_WAIT_SECONDS = 120.0


class RuntimeBackend(Protocol):
    async def dispatch_parsed_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        ...

    def attach_gateway_connection(self, ws: Any, send_lock: asyncio.Lock) -> None:
        ...

    async def on_gateway_disconnect(self, ws: Any, remote: Any) -> None:
        ...


class ExecutionAdmission:
    """Hold execution RPCs until Runtime reports ``AGENT_READY``."""

    def __init__(
        self,
        readiness: Readiness,
        *,
        queue_limit: int = _DEFAULT_QUEUE_LIMIT,
        wait_seconds: float = _DEFAULT_WAIT_SECONDS,
        registry: RequestRegistry | None = None,
        forwarder: EventForwarder | None = None,
    ) -> None:
        self._readiness = readiness
        self._queue_limit = queue_limit
        self._wait_seconds = wait_seconds
        self._registry = registry or RequestRegistry()
        self._forwarder = forwarder
        self._backend: RuntimeBackend | None = None
        self._waiting = 0
        self._lock = asyncio.Lock()
        self._boot_identity: float | str | None = self._read_process_identity()
        from jiuwenswarm.server.front.state_replay import FrontStateReplay

        self._state_replay = FrontStateReplay()

    @staticmethod
    def _read_process_identity() -> float | str | None:
        """Pin this Front process so a restart scan skips its in-flight admissions."""
        try:
            import os

            from jiuwenswarm.common.process_identity import read_process_identity

            return read_process_identity(os.getpid())
        except Exception:  # noqa: BLE001
            logger.exception("[Front] process identity unavailable for admissions")
            return None

    @property
    def backend(self) -> RuntimeBackend | None:
        return self._backend

    @property
    def registry(self) -> RequestRegistry:
        return self._registry

    async def _persist_accept(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> bool:
        if not is_session_work_request(request):
            return True
        session_id = str((request.params or {}).get("session_id") or request.session_id or "")
        if not session_id or not request.request_id:
            await self._reject(ws, request, send_lock, "BAD_REQUEST", "session_id and request_id are required")
            return False

        def accept() -> tuple[SessionStateProjection, bool]:
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

            with bind_control_tenant(request):
                return SessionExecutionStateStore().accept_once(
                    session_id, str(request.request_id), str(request.channel_id or ""),
                    owner_boot=self._boot_identity,
                )

        try:
            projection, fresh = await asyncio.to_thread(accept)
        except Exception:  # noqa: BLE001
            logger.exception("[Front] execution admission persistence failed session_id=%s", session_id)
            await self._reject(ws, request, send_lock, "STATE_UNAVAILABLE", "execution state unavailable")
            return False
        logger.warning(
            "[Front] admission_persisted request_id=%s session_id=%s fresh=%s revision=%s "
            "is_processing=%s",
            request.request_id, session_id, fresh, projection.revision, projection.is_processing,
        )
        if not fresh:
            await self._reject(ws, request, send_lock, "DUPLICATE_REQUEST", "request was already accepted")
            return False
        await self._push_committed_state(ws, request, send_lock, projection)
        return True

    async def _settle_unforwarded(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock, state: str, reason: str,
    ) -> None:
        if not is_session_work_request(request):
            return
        session_id = str((request.params or {}).get("session_id") or request.session_id or "")

        def settle() -> SessionStateProjection:
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

            with bind_control_tenant(request):
                return SessionExecutionStateStore().apply(
                    session_id=session_id, execution_id=f"admission:{request.request_id}",
                    request_id=str(request.request_id), owner_instance="front",
                    state=state, reason=reason,
                )

        projection = await asyncio.to_thread(settle)
        await self._push_committed_state(ws, request, send_lock, projection)

    async def _publish_committed_projection(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock,
    ) -> None:
        """派发返回后发布已提交投影（spec §4 状态帧发布，普通轮收尾 idle 的来源）。

        Runtime 在流结束前已提交终态事实；这里把最新投影作为版本化
        chat.processing_status 推给客户端，普通轮的收尾不再依赖 Gateway 的
        无版本兜底帧。已派发取消由 _settle_unclaimed 发布终态，本方法读到的
        同 revision 帧在客户端版本化单调门下幂等。
        """
        if not is_session_work_request(request):
            return
        session_id = str((request.params or {}).get("session_id") or request.session_id or "")
        if not session_id:
            return

        def read() -> tuple[Any, str | None]:
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

            with bind_control_tenant(request):
                store = SessionExecutionStateStore()
                return store.get(session_id), store.projection_owner_request_id(session_id)

        try:
            projection, owner_request_id = await asyncio.to_thread(read)
        except Exception:  # noqa: BLE001
            logger.exception("[Front] committed projection read failed session_id=%s", session_id)
            return
        if projection is None:
            logger.warning(
                "[Front] committed_projection_none request_id=%s session_id=%s",
                request.request_id, session_id,
            )
            return
        # 派发返回不是发布点（S_01 §4 增补）：team 交互轮在 runner accept 后即
        # 返回，此刻轮次的 RUNNING 事实可能尚未提交，最新投影仍属上一轮——把
        # 上一轮的 succeeded 推给前端会让作曲器提前退出处理态。投影归属与本次
        # 准入请求不一致时一律跳过；收敛帧由收敛分支发布。
        if owner_request_id is not None and owner_request_id != str(request.request_id):
            logger.warning(
                "[Front] committed_projection_skip_stale request_id=%s session_id=%s "
                "projection_owner=%s revision=%s state=%s",
                request.request_id, session_id, owner_request_id,
                projection.revision, projection.state,
            )
            return
        logger.warning(
            "[Front] committed_projection_publish request_id=%s session_id=%s revision=%s "
            "is_processing=%s state=%s",
            request.request_id, session_id, projection.revision,
            projection.is_processing, projection.state,
        )
        await self._push_committed_state(ws, request, send_lock, projection)

    async def _settle_unclaimed(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        if not is_session_work_request(request):
            return
        session_id = str((request.params or {}).get("session_id") or request.session_id or "")
        logger.warning(
            "[Front] settle_unclaimed enter request_id=%s session_id=%s",
            request.request_id, session_id,
        )

        def settle() -> SessionStateProjection | None:
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

            with bind_control_tenant(request):
                return SessionExecutionStateStore().settle_unclaimed(session_id, str(request.request_id))

        projection = await asyncio.to_thread(settle)
        if projection is None:
            logger.warning(
                "[Front] settle_unclaimed skipped request_id=%s session_id=%s",
                request.request_id, session_id,
            )
            return
        logger.warning(
            "[Front] settle_unclaimed settled request_id=%s session_id=%s state=%s reason=%s "
            "revision=%s is_processing=%s",
            request.request_id, session_id, projection.state, projection.reason,
            projection.revision, projection.is_processing,
        )
        await self._push_committed_state(ws, request, send_lock, projection)

    async def _push_committed_state(self, ws: Any, request: AgentRequest,
                                    send_lock: asyncio.Lock, projection: SessionStateProjection) -> None:
        from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

        session_id = projection.session_id
        wire = build_server_push_wire({
            "request_id": str(request.request_id),
            "channel_id": str(request.channel_id or ""),
            "session_id": session_id,
            "payload": {
                "event_type": "chat.processing_status",
                "is_processing": projection.is_processing,
                "runtime_state_revision": projection.revision,
                "is_complete": True,
            },
            "metadata": {"runtime_state_revision": projection.revision},
        })
        # 先入窗后发送：投递失败帧仍在窗口内，恢复查询时统一回放。
        self._state_replay.record(session_id, wire)
        logger.warning(
            "[Front] committed_state_push session_id=%s request_id=%s revision=%s is_processing=%s",
            session_id, request.request_id, projection.revision, projection.is_processing,
        )
        try:
            await self._send(ws, send_lock, wire)
        except Exception:  # noqa: BLE001
            logger.exception("[Front] committed admission state could not be pushed session_id=%s", session_id)

    async def replay_committed_state(
        self, ws: Any, send_lock: asyncio.Lock, session_id: str,
    ) -> int:
        """恢复查询后回放该会话窗口内的 Front 自产状态帧。

        客户端 revision 单调门保证幂等；帧按入窗时间序发送。
        返回回放帧数（诊断用）。
        """
        frames = self._state_replay.replay(session_id)
        for wire in frames:
            try:
                await self._send(ws, send_lock, wire)
            except Exception:  # noqa: BLE001
                logger.exception(
                    "[Front] state replay send failed session_id=%s frames=%s",
                    session_id, len(frames),
                )
                return len(frames)
        if frames:
            logger.info(
                "[Front] state replay session_id=%s frames=%s", session_id, len(frames)
            )
        return len(frames)

    def attach_backend(self, backend: RuntimeBackend) -> None:
        """Attach a dispatch target. Does not mark ``AGENT_READY``."""
        self._backend = backend

    def detach_backend(self) -> None:
        self._backend = None

    async def dispatch(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        if request.req_method == ReqMethod.CHAT_CANCEL:
            await self._dispatch_cancel(ws, request, send_lock)
            return
        state = self._readiness.state
        logger.info("[Front] admission request_id=%s session_id=%s channel_id=%s readiness=%s backend_present=%s",
                    request.request_id, request.session_id, request.channel_id, state.value, self._backend is not None)
        if state is ReadinessState.DRAINING:
            await self._reject(ws, request, send_lock, "RUNTIME_DRAINING", "AgentServer is shutting down")
            return
        if state is ReadinessState.FAILED:
            recovered, budget_exhausted = await self._try_recover_after_failed(request)
            if not recovered:
                detail = (
                    "AgentServer runtime failed and the automatic recovery "
                    "budget is exhausted; recover via config reload (设置→重载配置) "
                    "or restart the AgentServer process"
                    if budget_exhausted
                    else "AgentServer runtime failed"
                )
                await self._reject(ws, request, send_lock, "RUNTIME_FAILED", detail)
                return
            # Recovery path left FAILED behind; fall through so a warming
            # runtime queues the request and a ready one dispatches it.
        backend = self._backend
        if backend is not None and (self._readiness.snapshot()["agent_ready"]
                                    or getattr(backend, "accepts_warming", False)):
            try:
                tracked = await self._registry.register(request, queued=False)
            except DuplicateRequestError:
                await self._reject(ws, request, send_lock, "DUPLICATE_REQUEST", "duplicate active request_id")
                return
            if not await self._persist_accept(ws, request, send_lock):
                await self._registry.complete(tracked.request_id, tracked=tracked)
                return
            if not self._readiness.snapshot()["agent_ready"]:
                await self._emit_warming(ws, request, send_lock)
            try:
                logger.info("[Front] request_forwarding request_id=%s session_id=%s target=supervisor queued=False",
                            request.request_id, request.session_id)
                await backend.dispatch_parsed_request(ws, request, send_lock)
            finally:
                try:
                    await self._settle_unclaimed(ws, request, send_lock)
                finally:
                    await self._publish_committed_projection(ws, request, send_lock)
                    await self._registry.complete(tracked.request_id, tracked=tracked)
            return
        async with self._lock:
            if self._waiting >= self._queue_limit:
                reject = True
            else:
                self._waiting += 1
                reject = False
        if reject:
            await self._reject(
                ws, request, send_lock, "RUNTIME_QUEUE_FULL", "AgentServer runtime queue is full"
            )
            return
        try:
            tracked = await self._registry.register(request, queued=True)
        except DuplicateRequestError:
            async with self._lock:
                self._waiting -= 1
            await self._reject(ws, request, send_lock, "DUPLICATE_REQUEST", "duplicate active request_id")
            return
        try:
            # Outer guard: release the queued registry entry on every exit,
            # including a teardown that lands while admission state is still
            # being persisted (that step awaits a worker thread, so it can be
            # cancelled before the warming window is even entered).
            try:
                if not await self._persist_accept(ws, request, send_lock):
                    return
                logger.info("[Front] request_queued request_id=%s session_id=%s queue_depth=%s wait_seconds=%s",
                            request.request_id, request.session_id, self._waiting, self._wait_seconds)
                await self._emit_warming(ws, request, send_lock)
                ready = await self._wait_ready_or_cancel(tracked)
            finally:
                # _waiting is the queue-admission budget checked against
                # queue_limit above: release it the moment the request
                # graduates from the queue — a streaming dispatch can run for
                # minutes, and holding the slot that long would reject new
                # requests as RUNTIME_QUEUE_FULL even though they are
                # admittable.
                async with self._lock:
                    self._waiting -= 1
            if tracked.cancelled.is_set():
                await self._settle_unforwarded(ws, request, send_lock, "cancelled", "request_cancelled")
                await self._reject(
                    ws, request, send_lock, "REQUEST_CANCELLED", "request cancelled while runtime warming"
                )
                return
            state = self._readiness.state
            if state is ReadinessState.DRAINING:
                await self._settle_unforwarded(ws, request, send_lock, "interrupted", "runtime_draining")
                await self._reject(ws, request, send_lock, "RUNTIME_DRAINING", "AgentServer is shutting down")
                return
            if state is ReadinessState.FAILED or not ready or self._backend is None:
                await self._settle_unforwarded(ws, request, send_lock, "interrupted", "runtime_unavailable")
                code = "RUNTIME_FAILED" if state is ReadinessState.FAILED else "RUNTIME_WARMING"
                message = (
                    "AgentServer runtime failed"
                    if code == "RUNTIME_FAILED"
                    else "AgentServer runtime is still warming"
                )
                await self._reject(ws, request, send_lock, code, message)
                return
            await self._registry.mark_dispatched(tracked.request_id, tracked=tracked)
            try:
                logger.info("[Front] request_forwarding request_id=%s session_id=%s target=supervisor queued=True",
                            request.request_id, request.session_id)
                await self._backend.dispatch_parsed_request(ws, request, send_lock)
            finally:
                await self._settle_unclaimed(ws, request, send_lock)
        finally:
            # The queued entry must be released on EVERY exit. Cancellation
            # (connection teardown cancels this task while the request waits
            # out the warming window) or a failing rejection send used to
            # leave the entry in the registry forever: the snapshot grew
            # without bound and a client retry with the same stable
            # request_id was rejected as a duplicate.
            await self._registry.complete(tracked.request_id, tracked=tracked)

    async def _dispatch_cancel(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
    ) -> None:
        """Cancel queued work immediately; forward to Runtime when attached."""
        session_id = str(request.session_id or "").strip()
        params = request.params if isinstance(request.params, dict) else {}
        target_id = str(params.get("target_request_id") or params.get("request_id") or "").strip()
        cancelled = (
            await self._registry.cancel_session(session_id, owner=request)
            if session_id and not target_id else []
        )
        if target_id:
            tracked = await self._registry.cancel(target_id, owner=request)
            if tracked is not None and tracked not in cancelled:
                cancelled.append(tracked)
        backend = self._backend
        logger.info(
            "[Front] cancel_routed request_id=%s session_id=%s target_request_id=%s "
            "cancelled_queued_count=%s target=%s",
            request.request_id, session_id, target_id, len(cancelled), "supervisor" if backend else "local",
        )
        if backend is not None:
            await backend.dispatch_parsed_request(ws, request, send_lock)
            return
        if cancelled:
            response = AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=True,
                payload={
                    "event_type": "chat.interrupt_result",
                    "success": True,
                    "queued": True,
                    "cancelled": [item.request_id for item in cancelled],
                    "readiness": self._readiness.state.value,
                },
                metadata=request.metadata,
            )
            await self._send(ws, send_lock, encode_response(response, response_id=request.request_id))
            return
        await self._reject(
            ws,
            request,
            send_lock,
            "RUNTIME_WARMING",
            "AgentServer runtime is still warming",
        )

    async def _try_recover_after_failed(self, request: AgentRequest) -> tuple[bool, bool]:
        """Recover a FAILED runtime on behalf of the arriving request.

        R-185: a heavy-load kill leaves the runtime in the sticky FAILED
        state; refusing every work request kept the AgentServer dead until a
        manual config reload. Any execution-plane request now drives the same
        Worker restart (the control plane — metadata/history — never reaches
        admission, so read-only traffic cannot trigger restarts). Automatic
        attempts are bounded per FAILED episode by the supervisor; the
        operator config reload bypasses the budget. Returns
        ``(recovered, budget_exhausted)`` so the caller can reject with a
        friendly, recoverable error instead of a bare failure.
        """
        operator_initiated = request.req_method == ReqMethod.AGENT_RELOAD_CONFIG
        recover = getattr(self._backend, "recover_from_failed", None)
        if not callable(recover):
            return False, False
        try:
            recovered = bool(await recover(operator_initiated=operator_initiated))
        except Exception:  # noqa: BLE001
            logger.exception(
                "[Front] runtime recovery attempt failed: request_id=%s",
                request.request_id,
            )
            return False, False
        budget_exhausted = (
            not operator_initiated
            and not recovered
            and bool(getattr(self._backend, "recovery_budget_exhausted", False))
        )
        return recovered, budget_exhausted

    async def _wait_ready_or_cancel(self, tracked: TrackedRequest) -> bool:
        ready_wait = asyncio.create_task(self._readiness.wait_agent_ready(self._wait_seconds))
        cancel_wait = asyncio.create_task(tracked.cancelled.wait())
        try:
            done, pending = await asyncio.wait(
                {ready_wait, cancel_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            # The parent task can be cancelled here (connection teardown
            # cancels the dispatch task while it waits out the warming
            # window): reclaim both waiters, or cancel_wait — whose event is
            # never set once the entry is completed — stays pending forever
            # and ready_wait lingers up to the full warming timeout.
            for waiter in (ready_wait, cancel_wait):
                if not waiter.done():
                    waiter.cancel()
            await asyncio.gather(ready_wait, cancel_wait, return_exceptions=True)
        if tracked.cancelled.is_set():
            return False
        ready_task = next((task for task in done if task is ready_wait), None)
        if ready_task is None:
            return False
        try:
            return bool(ready_task.result())
        except Exception as exc:  # noqa: BLE001
            logger.warning("[Front] readiness_wait_failed request_id=%s session_id=%s error_type=%s",
                           tracked.request_id, tracked.session_id, type(exc).__name__)
            return False

    async def _emit_warming(self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock) -> None:
        if not request.is_stream:
            return
        try:
            await self._send(
                ws,
                send_lock,
                runtime_warming_frame(
                    request, readiness_state=self._readiness.state.value
                ),
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Front] failed to emit runtime.warming: request_id=%s",
                request.request_id,
            )

    async def _reject(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        code: str,
        error: str,
    ) -> None:
        logger.warning("[Front] admission_rejected request_id=%s session_id=%s channel_id=%s code=%s readiness=%s",
                       request.request_id, request.session_id, request.channel_id, code, self._readiness.state.value)
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={
                "error": error,
                "code": code,
                "readiness": self._readiness.state.value,
            },
            metadata=request.metadata,
        )
        await self._send(ws, send_lock, encode_response(response, response_id=request.request_id))

    async def _send(self, ws: Any, send_lock: asyncio.Lock, payload: dict[str, Any]) -> None:
        if self._forwarder is not None:
            await self._forwarder.send(payload, ws=ws, send_lock=send_lock)
            return
        async with send_lock:
            await send_wire_payload(ws, payload)
