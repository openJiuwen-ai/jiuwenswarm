# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Execution dispatch inside the Worker. The Worker owns active requests."""

from __future__ import annotations

import asyncio
import gc
import inspect
import json
import logging
import os
import uuid
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import asdict
from enum import Enum
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from jiuwenswarm.common.external_cli_runtime import activate_external_cli_runtime_paths
from jiuwenswarm.common.log_context import bind_log_request, log_request_scope, unbind_log_request
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.session.model import (
    SessionExecutionSnapshot,
    SessionExecutionState,
    SessionLifecycleContext,
)
from jiuwenswarm.server.execution_state import (
    SessionExecutionStateStore,
)
from jiuwenswarm.server.execution_state import (
    is_session_work_request as _is_session_work_request,
)
from jiuwenswarm.server.ipc.io_loop import on_loop
from jiuwenswarm.server.ipc.protocol import (
    KIND_CANCEL,
    KIND_DELIVERY_ACK,
    KIND_GATEWAY_ATTACH,
    KIND_GATEWAY_DETACH,
    KIND_HEARTBEAT,
    KIND_REQUEST,
    KIND_REQUEST_DONE,
    KIND_REQUEST_DONE_ACK,
    KIND_SHUTDOWN,
    KIND_SNAPSHOT,
    KIND_STREAM_RETENTION,
    KIND_SUBSCRIBE,
    KIND_SUBSCRIBE_BY_ID,
    KIND_WIRE,
    IpcError,
    cancel_request,
    load_agent_request,
    request_scope,
)
from jiuwenswarm.server.ipc.stream import IpcConnection
from jiuwenswarm.server.worker.diagnostics import LoopBeat, heartbeat_reply
from jiuwenswarm.server.worker.event_store import DispatchRecord
from jiuwenswarm.server.worker.gateway_bridge import (
    WorkerGatewayBridge,
    begin_delivery_tracking,
    begin_request_dispatch,
    begin_request_generation,
    end_delivery_tracking,
    end_request_dispatch,
    end_request_generation,
)
from jiuwenswarm.server.worker.stall_context import request_metadata

logger = logging.getLogger(__name__)

_DRAIN_TIMEOUT = 5.0
_COMPLETION_REPLY_LIMIT = 2048
_COMPLETION_REPLY_TIMEOUT = 5.0


class _CompletionReplySender:
    """Bound completion replies without blocking the session's receive loop."""

    def __init__(self, conn: IpcConnection, generation: int) -> None:
        self.conn = conn
        self.generation = generation
        self._failure_loop = asyncio.get_running_loop()
        self._loop = getattr(conn, "io_loop", self._failure_loop)
        self.failure: asyncio.Future[IpcError] = self._failure_loop.create_future()
        self._error: IpcError | None = None
        self._pending: dict[str, dict[str, Any]] = {}
        self._ready = asyncio.Event()
        self._closing = False
        self._task: asyncio.Task[None] | None = None

    async def enqueue(self, frame: dict[str, Any]) -> None:
        await on_loop(self._loop, self._enqueue(frame))

    async def _enqueue(self, frame: dict[str, Any]) -> None:
        if self._closing:
            raise IpcError("completion reply sender is closing")
        if self._error is not None:
            raise self._error
        dispatch_id = str(frame.get("dispatch_id") or "")
        if dispatch_id in self._pending:
            return
        # Include the in-flight write in the bound and coalesce its retries.
        if len(self._pending) >= _COMPLETION_REPLY_LIMIT:
            raise IpcError("completion reply backlog exceeded")
        self._pending[dispatch_id] = frame
        self._ready.set()
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="runtime-completion-replies")

    def _fail(self, error: IpcError) -> None:
        self._error = error

        def report() -> None:
            if not self.failure.done():
                self.failure.set_result(error)

        try:
            self._failure_loop.call_soon_threadsafe(report)
        except RuntimeError:
            logger.debug("[Worker] completion reply owner loop already closed")

    async def _run(self) -> None:
        try:
            while True:
                await self._ready.wait()
                while self._pending:
                    dispatch_id = next(iter(self._pending))
                    send = getattr(self.conn, "send_with_write_timeout", None)
                    if send is not None:
                        await send(self._pending[dispatch_id], _COMPLETION_REPLY_TIMEOUT)
                    else:
                        async with asyncio.timeout(_COMPLETION_REPLY_TIMEOUT):
                            await self.conn.send(self._pending[dispatch_id])
                    self._pending.pop(dispatch_id)
                self._ready.clear()
                if self._closing:
                    return
        except TimeoutError:
            self._fail(IpcError("completion reply send timed out"))
        except Exception as exc:  # noqa: BLE001 - retire this IPC session on write failure
            self._fail(IpcError(f"completion reply send failed: {exc}"))

    async def close(self, *, flush: bool = False, timeout: float = _COMPLETION_REPLY_TIMEOUT) -> None:
        try:
            await on_loop(self._loop, self._close(flush=flush, timeout=timeout))
        except asyncio.CancelledError:
            await on_loop(self._loop, self._close(flush=False, timeout=0))
            raise

    async def _close(self, *, flush: bool, timeout: float) -> None:
        self._closing = True
        if self._task is None:
            return
        try:
            if flush:
                # Cancelling a native pipe write closes the pipe. Give a normal
                # shutdown time to finish replies before it sends shutdown.done.
                self._ready.set()
                await asyncio.wait({self._task}, timeout=max(0.0, min(timeout, _COMPLETION_REPLY_TIMEOUT)))
        finally:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._pending.clear()


def _question_body_matches(body: Any, response_kind: Any = None) -> dict[str, Any] | None:
    """提问 body 判定核心：展平 delta/result 嵌套后，event_type 缺失回落 response_kind。

    与 _question_recovery_filter 及身份型重放共用（atomgit 9722 id=200378287、
    9707 id=199769142-④）——两处判据同源，禁止各自演化。"""
    if not isinstance(body, dict):
        return None
    nested = body.get("delta") if isinstance(body.get("delta"), dict) else body.get("result")
    if isinstance(nested, dict):
        body = {**body, **nested}
    return body if (body.get("event_type") or response_kind) == "chat.ask_user_question" else None


def _question_frame_body(wire: Any) -> dict[str, Any] | None:
    """wire 顶层帧 → 提问 body（同源判据）。response_kind 与提问标识穿透
    保留帧包装层（外层 wire 或内层壳均可携带）。"""
    if not isinstance(wire, dict):
        return None
    shell = wire.get("body") or wire.get("payload")
    if not isinstance(shell, dict):
        return None
    response_kind = wire.get("response_kind", shell.get("response_kind"))
    inner = shell.get("body") if isinstance(shell.get("body"), dict) else None
    body = {**shell, **inner} if inner else shell
    return _question_body_matches(body, response_kind)


class WorkerDispatcher:
    """Turn IPC messages into Runtime calls and stream wire frames back."""

    def __init__(self, bridge: WorkerGatewayBridge, beat: LoopBeat | None = None) -> None:
        self._bridge = bridge
        self._beat = beat
        self._lock = asyncio.Lock()
        self._runtime: Any = None
        self._ready = False
        self._attached = False
        self._queued: list[tuple[int, AgentRequest, str]] = []
        self._tasks: dict[asyncio.Task[None], int] = {}
        self._request_tasks: dict[str, asyncio.Task[Any]] = {}
        self.idle_maintenance: Callable[[], None] | None = None
        self._idle_timer: asyncio.TimerHandle | None = None
        self._state_lock = asyncio.Lock()
        self.shutdown_requested = False
        self._draining = False
        self._failure = ""
        self._startup_priorities: dict[str, tuple[Any, Any, object]] = {}
        self._completion_reply_sender: _CompletionReplySender | None = None
        self._published_state_revisions: dict[str, int] = {}

    def completion_replies(self, conn: IpcConnection) -> _CompletionReplySender:
        """Return the bounded reply sender owned by the current IPC session."""
        sender = self._completion_reply_sender
        generation = self._bridge.holder.generation
        if sender is None:
            sender = self._completion_reply_sender = _CompletionReplySender(conn, generation)
        elif sender.conn is not conn or sender.generation != generation:
            raise IpcError("previous completion reply sender is still attached")
        return sender

    async def retire_completion_replies(
        self, generation: int | None = None, *, flush: bool = False, timeout: float = _COMPLETION_REPLY_TIMEOUT,
    ) -> None:
        """Drop transport replies without cancelling accepted Runtime work."""
        sender = self._completion_reply_sender
        if sender is not None and (generation is None or sender.generation == generation):
            self._completion_reply_sender = None
            await sender.close(flush=flush, timeout=timeout)

    async def bind_runtime(self, runtime: Any) -> None:
        """Publish the Runtime before it reports ``AGENT_READY``."""
        async with self._state_lock:
            self._runtime = runtime
        execution_runtime_getter = getattr(runtime, "_execution_runtime", None)
        execution_runtime = execution_runtime_getter() if callable(execution_runtime_getter) else runtime
        coordinator = getattr(execution_runtime, "_session_coordinator", None)
        registry = getattr(coordinator, "_registry", None)
        install_sink = getattr(registry, "set_before_change", None)
        if callable(install_sink):
            owner_instance = self._bridge.events.instance
            store = SessionExecutionStateStore()
            owner_pid = os.getpid()
            try:
                from jiuwenswarm.common.process_identity import read_process_identity

                owner_identity: float | str | None = read_process_identity(owner_pid)
            except Exception:  # noqa: BLE001
                logger.exception("[Worker] owner process identity unavailable for execution facts")
                owner_identity = None

            def commit_execution(snapshot: SessionExecutionSnapshot) -> None:
                if snapshot.team is not None and snapshot.team.observation_only:
                    # A persistent observer's lifetime is not conversation
                    # work; it must never enter the busy projection.
                    return
                projection = store.apply(
                    session_id=snapshot.session_id,
                    execution_id=snapshot.execution_id,
                    request_id=snapshot.root_request_id or snapshot.request_id or snapshot.execution_id,
                    owner_instance=owner_instance,
                    state=snapshot.state.value,
                    reason=snapshot.error or "",
                    wait_kind=snapshot.wait_kind.value if snapshot.wait_kind else None,
                    channel_id=snapshot.channel_id,
                    owner_pid=owner_pid,
                    owner_identity=owner_identity,
                )
                logger.warning(
                    "[Worker] execution_fact_committed session_id=%s execution_id=%s request_id=%s "
                    "state=%s reason=%r revision=%s owner=%s pid=%s",
                    snapshot.session_id, snapshot.execution_id,
                    snapshot.root_request_id or snapshot.request_id or snapshot.execution_id,
                    snapshot.state.value, snapshot.error or "",
                    projection.revision, owner_instance, owner_pid,
                )
                self._publish_committed_state(
                    projection,
                    request_id=snapshot.root_request_id or snapshot.request_id or snapshot.execution_id,
                    channel_id=snapshot.channel_id,
                )

            install_sink(commit_execution)
        # This is a Worker-owned event sink even while Gateway is offline.
        await self._bind_runtime_gateway(runtime)

    def _publish_committed_state(
        self, projection: Any, *, request_id: str | None = None,
        channel_id: str = "",
    ) -> None:
        """发布已提交投影的状态帧（spec §4 终态时序的最后一步）。

        执行事实每次 revision 推进都发一条版本化 chat.processing_status：
        Web 的版本化单调门保证幂等，普通轮的收尾 idle 因此不再依赖
        Gateway 的无版本兜底帧或客户端的 metadata 兜底查询。同一 revision
        的重复提交不重发。

        帧的两个硬约束（Team 常驻轮收敛 idle 失联的根因）：
        - request_id 必须是客户端轮请求 id（root request）：Gateway 的
          AgentServer 客户端按 request_id 寻址目标流队列——用 execution_id 会
          落进"无目标队列"被静默丢弃。
        - wire 必须是 E2A server-push 形状（build_server_push_wire）：状态帧
          随轮次流注入，Gateway 流解析器只认 E2A/legacy chunk 形状——手搓
          5 键 dict 会让整个轮次流在首个状态帧上解析失败（chat.error）。
        """
        if projection is None:
            return
        session_id = str(getattr(projection, "session_id", "") or "")
        revision = getattr(projection, "revision", None)
        if not session_id or not isinstance(revision, int):
            return
        last = self._published_state_revisions.get(session_id)
        if last is not None and revision <= last:
            return
        self._published_state_revisions[session_id] = revision
        from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

        payload = {
            "event_type": "chat.processing_status",
            "session_id": session_id,
            "request_id": str(request_id or getattr(projection, "execution_id", "") or ""),
            "is_processing": bool(projection.is_processing),
            "is_complete": True,
            "runtime_state_revision": revision,
        }
        wire = json.dumps(build_server_push_wire({
            "request_id": payload["request_id"],
            "channel_id": channel_id,
            "session_id": session_id,
            "payload": payload,
            "metadata": {"runtime_state_revision": revision},
        }))

        async def publish() -> None:
            try:
                await self._bridge.send(wire)
            except Exception:  # noqa: BLE001
                logger.info(
                    "[Worker] committed state publish deferred session_id=%s revision=%s",
                    session_id, revision,
                )

        try:
            task = asyncio.get_running_loop().create_task(publish())
        except RuntimeError:
            return
        self._tasks[task] = self._bridge.holder.generation
        task.add_done_callback(self._forget_task)

    async def _bind_runtime_gateway(self, runtime: Any) -> None:
        bind = getattr(runtime, "bind_gateway_transport", None)
        if not callable(bind):
            bind = getattr(runtime, "attach_gateway_connection", None)
        if callable(bind):
            result = bind(self._bridge, self._lock)
            if inspect.isawaitable(result):
                await result

    async def mark_ready(self) -> None:
        # This callback runs before optional tasks released by minimum_ready.
        # Claim priority before set_available can suspend and before spawning
        # queued dispatch; pausing inside Runtime dispatch alone is too late.
        runtime = self._runtime
        preparation = getattr(runtime, "_preparation_registry", None)
        if preparation is not None and not getattr(runtime, "_execution_minimum_observed", False):
            for _generation, request, dispatch_id in self._queued:
                if (request.req_method not in {ReqMethod.CHAT_SEND, ReqMethod.CHAT_RESUME, ReqMethod.CHAT_ANSWER}
                        or dispatch_id in self._startup_priorities):
                    continue
                token = preparation.pause_background()
                tokens = getattr(runtime, "_startup_preparation_tokens", None)
                if tokens is None:
                    tokens = runtime._startup_preparation_tokens = set()
                tokens.add(token)
                self._startup_priorities[dispatch_id] = (runtime, preparation, token)
        # Mailbox execution is owned by the resident Runtime. It must not wait
        # for the legacy in-process WebSocket connection handler to run.
        service = getattr(self._runtime, "_session_message_service", None)
        if service is not None:
            try:
                await service.set_available(True)
            except BaseException:
                for dispatch_id in list(self._startup_priorities):
                    self._release_startup_priority(dispatch_id)
                raise
        async with self._state_lock:
            self._ready = True
            queued = self._queued
            self._queued = []
        for generation, request, dispatch_id in queued:
            if self._draining:
                logger.info(
                    "[Worker] queued_request_retired reason=draining request_id=%s dispatch_id=%s generation=%s",
                    request.request_id, dispatch_id, generation,
                )
                self._release_startup_priority(dispatch_id)
                self._bridge.events.finish(dispatch_id)
                continue
            self._spawn(self._run_request(request, generation, dispatch_id), generation)

    def _release_startup_priority(self, dispatch_id: str) -> None:
        owner = self._startup_priorities.pop(dispatch_id, None)
        if owner is None:
            return
        runtime, preparation, token = owner
        preparation.resume_background(token)
        getattr(runtime, "_startup_preparation_tokens", set()).discard(token)

    async def mark_failed(self, reason: str) -> None:
        async with self._state_lock:
            self._failure = reason
            queued, self._queued = self._queued, []
        for generation, request, dispatch_id in queued:
            self._release_startup_priority(dispatch_id)
            self._bridge.events.complete(dispatch_id, state="failed", error=reason)
            await self._finish(generation, request.request_id, ok=False, error=reason,
                               delivered=False, dispatch_id=dispatch_id)

    def _accepts_completion_identity(self, message: dict[str, Any]) -> bool:
        """Validate reclamation identity after the session-generation guard."""
        return (type(message.get("generation")) is int
                and message.get("worker_instance") == self._bridge.events.instance)

    async def handle(self, message: dict[str, Any], conn: IpcConnection) -> bool:
        """Handle one frame. Return False when the session should close."""
        kind = str(message.get("kind") or "")
        generation = self._bridge.holder.generation
        if not _frame_matches_session(message, generation):
            logger.warning(
                "[Worker] dropped stale ipc kind=%s generation=%s current=%s request_id=%s dispatch_id=%s",
                kind,
                message.get("generation"),
                generation,
                message.get("request_id"), message.get("dispatch_id"),
            )
            return True
        if kind == KIND_HEARTBEAT:
            # Loop-driven fallback: the named-pipe fast path already answered
            # this ping off-loop, so this branch serves stream transports.
            beat_age = self._beat.age if self._beat is not None else None
            await conn.send(heartbeat_reply(beat_age, probe_id=message.get("probe_id")))
            return True
        if kind == KIND_DELIVERY_ACK:
            self._bridge.acknowledge(message)
            return True
        if kind == KIND_REQUEST_DONE_ACK:
            record = self._bridge.events.records.get(str(message.get("dispatch_id") or ""))
            if (self._accepts_completion_identity(message)
                    and (record is None or record.completion is not None)):
                if record is not None:
                    record.awaiting_completion_ack = False
                    self._bridge.events.finish(record.dispatch_id)
                # Repeated receipts remain valid after the journal was pruned.
                # Front can forget its retry only once this response arrives.
                await self.completion_replies(conn).enqueue({
                    "kind": KIND_REQUEST_DONE_ACK, "dispatch_id": message.get("dispatch_id"),
                    "generation": generation, "worker_instance": self._bridge.events.instance,
                    "acknowledged": True,
                })
            return True
        if kind == KIND_STREAM_RETENTION:
            retained = message.get("dispatch_ids")
            if (not self._accepts_completion_identity(message)
                    or not isinstance(retained, list) or not all(isinstance(item, str) for item in retained)):
                return True
            retained = set(retained)
            for record in list(self._bridge.events.records.values()):
                if not record.awaiting_completion_ack or record.admitted_generation is None:
                    continue
                from_previous_generation = record.admitted_generation < generation
                if not from_previous_generation or record.dispatch_id in retained:
                    continue
                record.awaiting_completion_ack = False
                if not record.active:
                    self._bridge.events.finish(record.dispatch_id)
            return True
        if kind == KIND_SUBSCRIBE:
            self._spawn(self._subscribe(message, conn, generation), generation)
            return True
        if kind == KIND_SUBSCRIBE_BY_ID:
            self._spawn(self._subscribe_by_id(message, conn, generation), generation)
            return True
        if kind == KIND_SHUTDOWN:
            self.shutdown_requested = True
            return False
        if kind == KIND_GATEWAY_ATTACH:
            async with self._state_lock:
                self._attached = True
                runtime = self._runtime
            if runtime is not None:
                await self._bind_runtime_gateway(runtime)
            return True
        if kind == KIND_GATEWAY_DETACH:
            await self.detach_gateway(message.get("remote"))
            return True
        if kind == KIND_CANCEL:
            request = cancel_request(message)
            if await self._drop_queued_cancel(request):
                await self._finish(
                    generation,
                    str(request.request_id or ""),
                    ok=True,
                    error="",
                    delivered=False,
                )
                return True
            self._spawn(self._run_request(request, generation, str(message.get("dispatch_id") or "")), generation)
            return True
        if kind == KIND_REQUEST:
            payload = message.get("payload")
            if not isinstance(payload, dict):
                logger.warning(
                    "[Worker] request_rejected reason=missing_payload request_id=%s dispatch_id=%s generation=%s",
                    message.get("request_id"), message.get("dispatch_id"), generation,
                )
                await self._done(
                    conn,
                    str(message.get("request_id") or ""),
                    generation=generation,
                    ok=False,
                    error="missing payload",
                )
                return True
            try:
                request = load_agent_request(payload)
            except Exception as exc:
                with log_request_scope(None, message.get("request_id")):
                    logger.warning(
                        "[Worker] request_rejected reason=invalid_request "
                        "request_id=%s dispatch_id=%s generation=%s error_type=%s",
                        message.get("request_id"), message.get("dispatch_id"), generation, type(exc).__name__,
                    )
                raise
            dispatch_id = str(message.get("dispatch_id") or uuid.uuid4().hex)
            # Connection-level identity across the Front/Worker split (P1 gate):
            # the supervisor copies X-Jiuwen-Gateway-Internal from the protocol
            # connection's handshake headers into the IPC envelope; re-attach it
            # here as a trusted process-local attribute for the management-side
            # gate. Wire JSON cannot produce this attribute (load_agent_request
            # maps fields explicitly), so the only forgery surface left is
            # guessing the shared secret itself.
            setattr(request, "_gateway_internal_ticket", str(message.get("gateway_internal") or ""))
            with log_request_scope(request.session_id, request.request_id):
                logger.info(
                    "[Worker] request_received source=supervisor request_id=%s session_id=%s channel_id=%s "
                    "method=%s dispatch_id=%s generation=%s worker_instance=%s pid=%s",
                    request.request_id, request.session_id, request.channel_id,
                    request.req_method.value if request.req_method else "", dispatch_id, generation,
                    self._bridge.events.instance, os.getpid(),
                )
            try:
                record = self._bridge.events.register(request, dispatch_id)
                if request.is_stream:
                    record.delivery_generation = generation
                    record.awaiting_completion_ack = True
                    record.admitted_generation = generation
            except ValueError as exc:
                with log_request_scope(request.session_id, request.request_id):
                    logger.warning(
                        "[Worker] request_rejected reason=registration_failed "
                        "request_id=%s dispatch_id=%s error_type=%s",
                        request.request_id, dispatch_id, type(exc).__name__,
                    )
                await self._done(conn, str(request.request_id or ""), generation=generation,
                                 dispatch_id=dispatch_id, ok=False, error=str(exc))
                return True
            if request.req_method == ReqMethod.CHAT_CANCEL and not self._ready:
                await self._drop_queued_cancel(request)
                # The reader must remain available to receive delivery ACKs.
                self._spawn(self._cancel_response(request, generation, dispatch_id), generation)
            else:
                self._spawn(self._run_request(request, generation, dispatch_id), generation)
            return True
        logger.info("[Worker] ignored ipc kind=%s", kind)
        return True

    @staticmethod
    def _record_executions(
        record: DispatchRecord,
        executions: Sequence[SessionExecutionSnapshot],
    ) -> list[SessionExecutionSnapshot]:
        matching_executions = []
        for execution in executions:
            matches_execution = execution.execution_id == record.last_execution_id
            matches_request = record.request.request_id in {execution.request_id, execution.root_request_id}
            if matches_execution or matches_request:
                matching_executions.append(execution)
        return matching_executions

    def _runtime_session_state(self, request: AgentRequest, *, across_channels: bool = False):
        """Runtime-owned execution ledger, for delivery bookkeeping only.

        The session execution projection owns is_processing; the ledger here
        only matches interactions and dispatches to the runtime's executions.
        """
        if self._runtime is None:
            return None
        getter = getattr(self._runtime, "_execution_runtime", None)
        runtime = getter() if callable(getter) else self._runtime
        snapshot_getter = getattr(runtime, "get_session_snapshot", None)
        if not callable(snapshot_getter):
            return None
        return snapshot_getter(request.params.get("session_id") or request.session_id or "")

    async def detach_gateway(self, remote: object = None) -> None:
        """Detach delivery only. Execution and scheduled work remain Worker-owned."""
        async with self._state_lock:
            if not self._attached:
                return
            self._attached = False
        self._bridge.detach(self._bridge.holder.generation)

    async def retire_generation(self, generation: int) -> None:
        """Invalidate transport delivery waiters, retaining accepted execution."""
        self._bridge.detach(generation)
        await self.retire_completion_replies(generation)

    async def drain(self, *, timeout: float = _DRAIN_TIMEOUT) -> bool:
        """Stop new work and cancel active dispatch.

        Return False when a task is still running after ``timeout``. The caller
        must not shut the Runtime down while that task can still use it.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        async with self._state_lock:
            self._draining = True
            self._cancel_idle_timer()
            self.shutdown_requested = True
            for dispatch_id in list(self._startup_priorities):
                self._release_startup_priority(dispatch_id)
            for _generation, _request, dispatch_id in self._queued:
                self._bridge.events.complete(dispatch_id, state="cancelled", error="worker shutting down")
            self._queued.clear()
            tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await self.retire_completion_replies(flush=True, timeout=timeout)
        if not tasks:
            return True
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        done, pending = await asyncio.wait(set(tasks), timeout=remaining)
        for task in pending:
            logger.warning("[Worker] dispatch still running after shutdown timeout")
        for task in done:
            if task.cancelled():
                continue
            exc = task.exception()
            if exc is not None:
                logger.warning("[Worker] dispatch ended during shutdown: %s", exc)
        return not pending

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _maintain_if_idle(self) -> None:
        self._idle_timer = None
        if not self._draining and not self._tasks and not self._queued:
            if self.idle_maintenance is not None:
                self.idle_maintenance()

    def _spawn(self, coro: Any, generation: int) -> None:
        self._cancel_idle_timer()
        task = asyncio.create_task(coro)
        self._tasks[task] = generation
        task.add_done_callback(self._forget_task)

    def _forget_task(self, task: asyncio.Task) -> None:
        self._tasks.pop(task, None)
        if self.idle_maintenance is not None and not self._draining and not self._tasks:
            self._cancel_idle_timer()
            # Short gaps between sequential sessions rarely last two seconds.
            # Near the worker's full-scan threshold, use the next quiet gap
            # while still letting a new dispatch cancel maintenance.
            pressure = gc.isenabled() and gc.get_threshold() == (700, 10, 100) and gc.get_count()[2] >= 90
            delay = 0.01 if pressure else 2.0
            self._idle_timer = asyncio.get_running_loop().call_later(delay, self._maintain_if_idle)
        if not task.cancelled() and task.exception() is not None:
            logger.error("[Worker] background dispatch failed", exc_info=task.exception())

    async def _drop_queued_cancel(self, request: AgentRequest) -> bool:
        """Drop a cancel that arrived before Runtime exists. Return True when handled."""
        target = str((request.params or {}).get("target_request_id")
                     or (request.params or {}).get("request_id") or "")
        session_id = request.session_id or ""
        async with self._state_lock:
            if self._ready or self._draining:
                return self._draining
            kept: list[tuple[int, AgentRequest, str]] = []
            dropped: list[tuple[int, AgentRequest, str]] = []
            for generation, queued, dispatch_id in self._queued:
                same_request = bool(target) and str(queued.request_id or "") == target
                same_session = bool(session_id) and (queued.session_id or "") == session_id
                same_owner = request_scope(queued)[:4] == request_scope(request)[:4]
                if same_owner and ((same_request and (not session_id or same_session))
                                   if target else same_session):
                    dropped.append((generation, queued, dispatch_id))
                    continue
                kept.append((generation, queued, dispatch_id))
            self._queued = kept
        for generation, queued, dispatch_id in dropped:
            self._release_startup_priority(dispatch_id)
            logger.info(
                "[Worker] cancelled queued request_id=%s generation=%s",
                queued.request_id,
                generation,
            )
            await self._finish(
                generation,
                str(queued.request_id or ""),
                ok=False,
                error="cancelled before runtime ready",
                delivered=False,
                dispatch_id=dispatch_id,
            )
            self._bridge.events.complete(dispatch_id, state="cancelled", error="cancelled before runtime ready")
        return True

    async def _run_request(self, request: AgentRequest, generation: int, dispatch_id: str = "") -> None:
        # Bind the parent in the execution task and restore its ambient context.
        trace_token = None
        traceparent = (request.metadata or {}).get("traceparent")
        if isinstance(traceparent, str) and traceparent:
            parent = TraceContextTextMapPropagator().extract(
                {"traceparent": traceparent},
                context=otel_context.Context(),
            )
            if trace.get_current_span(parent).get_span_context().is_valid:
                trace_token = otel_context.attach(parent)
        # Logs written while this request is handled carry its session id and request id.
        log_context = bind_log_request(request.session_id, request.request_id)
        try:
            beat = getattr(self, "_beat", None)
            activity = beat.activity(request_metadata(request, dispatch_id)) if beat is not None else nullcontext()
            scope = nullcontext()
            projects = nullcontext()
            if request.req_method in {ReqMethod.CHAT_SEND, ReqMethod.SESSION_CREATE} and self._ready:
                from jiuwenswarm.common.config import turn_config_scope
                from jiuwenswarm.server.runtime.session.project_store import (
                    project_binding_scope,
                )

                scope = turn_config_scope()
                projects = project_binding_scope()
            with activity, scope, projects:
                await self._dispatch_request(request, generation, dispatch_id)
        except asyncio.CancelledError:
            logger.info("[Worker] request_task_cancelled request_id=%s dispatch_id=%s generation=%s",
                        request.request_id, dispatch_id, generation)
            raise
        except Exception as exc:
            logger.warning(
                "[Worker] request_task_failed request_id=%s session_id=%s dispatch_id=%s generation=%s error_type=%s",
                request.request_id, request.session_id, dispatch_id, generation, type(exc).__name__,
            )
            raise
        finally:
            unbind_log_request(log_context)
            if trace_token is not None:
                otel_context.detach(trace_token)

    async def _dispatch_request(self, request: AgentRequest, generation: int, dispatch_id: str = "") -> None:
        if not dispatch_id:
            dispatch_id = uuid.uuid4().hex
            record = self._bridge.events.register(request, dispatch_id)
            if request.is_stream:
                record.delivery_generation = generation
                record.awaiting_completion_ack = True
                record.admitted_generation = generation
        if request.req_method == ReqMethod.CHAT_CANCEL:
            # A session interrupt ends the round it targets. Its pending
            # interactions (an ask_user popup waiting for input, a permission
            # card) are no longer answerable, and the snapshot must not report
            # the paused session as busy — otherwise every later metadata query
            # triggers a forced after:0 replay that resurrects the popup.
            self._bridge.events.retire_session_interactions(request)
        async with self._state_lock:
            if self._draining:
                self._release_startup_priority(dispatch_id)
                logger.info(
                    "[Worker] dropped request_id=%s generation=%s draining=%s",
                    request.request_id,
                    generation,
                    self._draining,
                )
                self._bridge.events.complete(dispatch_id, state="cancelled", error="worker shutting down")
                return
            runtime = self._runtime
            failure = self._failure
            if not failure and (runtime is None or not self._ready):
                # Waiting requests already occupy active dispatch slots.
                self._queued.append((generation, request, dispatch_id))
                logger.info(
                    "[Worker] request_queued request_id=%s session_id=%s "
                    "dispatch_id=%s generation=%s queue_depth=%s",
                    request.request_id, request.session_id, dispatch_id, generation, len(self._queued),
                )
                return
        if failure:
            logger.warning(
                "[Worker] request_rejected request_id=%s dispatch_id=%s generation=%s reason=runtime_failed",
                request.request_id, dispatch_id, generation,
            )
            self._release_startup_priority(dispatch_id)
            await self._finish(
                generation,
                str(request.request_id or ""),
                ok=False,
                error=failure,
                delivered=False,
                dispatch_id=dispatch_id,
            )
            self._bridge.events.complete(dispatch_id, state="failed", error=failure)
            return
        if request.req_method == ReqMethod.CHAT_CANCEL:
            await self._cancel_target_dispatch(request)
        # A resident worker outlives SDK installs made from the settings panel
        # (the gateway process), so refresh the managed paths before this turn;
        # team members backed by external CLIs probe and import them here.
        try:
            activate_external_cli_runtime_paths()
        except Exception:  # noqa: BLE001 - optional capability must not fail the turn
            logger.warning(
                "[Worker] managed external CLI runtime activation failed; "
                "external CLI members may stay unavailable this turn",
                exc_info=True,
            )
        gen_token = begin_request_generation(generation)
        dispatch_token = begin_request_dispatch(dispatch_id)
        from jiuwenswarm.runtime.execution_telemetry import (
            execution_entry_sink,
            sdk_entry_sink,
        )
        entry_token = execution_entry_sink.set(self._bridge.observe_execution_entry)
        minimum_token = sdk_entry_sink.set(getattr(runtime, "observe_execution_minimum_ready", None))
        token, box = begin_delivery_tracking()
        error = ""
        ok = True
        cancelled = False
        current_task = asyncio.current_task()
        if current_task is not None:
            self._request_tasks[dispatch_id] = current_task
        try:
            logger.info("[Worker] runtime_dispatch_started request_id=%s session_id=%s dispatch_id=%s generation=%s",
                        request.request_id, request.session_id, dispatch_id, generation)
            await runtime.dispatch_parsed_request(self._bridge, request, self._lock)
        except asyncio.CancelledError:
            cancelled = True
            raise
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = str(exc)
            logger.exception(
                "[Worker] dispatch failed: request_id=%s", request.request_id
            )
        finally:
            self._request_tasks.pop(dispatch_id, None)
            self._release_startup_priority(dispatch_id)
            execution_entry_sink.reset(entry_token)
            sdk_entry_sink.reset(minimum_token)
            end_delivery_tracking(token)
            end_request_generation(gen_token)
            end_request_dispatch(dispatch_token)
            self._bridge.events.finish(dispatch_id)
            if cancelled:
                # A targeted cancel may stop this dispatch before Runtime admits
                # it. Front still awaits request.done for this request, so report
                # the terminal here instead of leaving that waiter until the
                # connection closes. The canceling side owns the visible
                # interrupt result, so do not turn this into a gateway error.
                logger.info(
                    "[Worker] dispatch cancelled: request_id=%s generation=%s",
                    request.request_id,
                    generation,
                )
                await self._finish(
                    generation,
                    str(request.request_id or ""),
                    ok=True,
                    error="request cancelled",
                    delivered=False,
                    dispatch_id=dispatch_id,
                )
        await self._finish(
            generation,
            str(request.request_id or ""),
            ok=ok,
            error=error,
            delivered=bool(box),
            dispatch_id=dispatch_id,
        )

    async def _cancel_target_dispatch(self, request: AgentRequest) -> None:
        """Cancel the exact response owner even before Runtime allocates execution."""
        params = request.params or {}
        target = str(params.get("target_request_id") or "")
        if not target or params.get("expected_execution_id"):
            logger.info(
                "[Worker] cancel_routed request_id=%s target_request_id=%s target=runtime reason=%s",
                request.request_id, target,
                "execution_guard" if params.get("expected_execution_id") else "session_cancel",
            )
            return
        state = self._runtime_session_state(request)
        if state is not None and any(
            item.request_id == target or item.root_request_id == target for item in state.executions
        ):
            # Once admitted, Runtime must stop the domain producer before the
            # response task exits (particularly for Team streams).
            logger.info(
                "[Worker] cancel_routed request_id=%s target_request_id=%s target=runtime reason=execution_admitted",
                request.request_id, target,
            )
            return
        scope = request_scope(request)
        matches = [
            record for record in self._bridge.events.records.values()
            if record.scope == scope and record.request.request_id == target and record.active
        ]
        logger.info(
            "[Worker] cancel_routed request_id=%s session_id=%s target_request_id=%s target=dispatch matched_count=%s",
            request.request_id, request.session_id, target, len(matches),
        )
        for record in matches:
            task = self._request_tasks.get(record.dispatch_id)
            if task is None or task is asyncio.current_task() or task.done():
                continue
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._bridge.events.complete(record.dispatch_id, state="cancelled", error="request cancelled")

    async def _finish(
        self,
        generation: int,
        request_id: str,
        *,
        ok: bool,
        error: str,
        delivered: bool,
        dispatch_id: str = "",
    ) -> None:
        record = self._bridge.events.records.get(dispatch_id)
        logger.info(
            "[Worker] request_finished request_id=%s dispatch_id=%s generation=%s session_id=%s "
            "ok=%s delivered_to_gateway=%s last_sequence=%s",
            request_id, dispatch_id, generation, record.request.session_id if record else None,
            ok, delivered, record.last_sequence if record else None,
        )
        if record is not None and record.request.is_stream:
            async with self._bridge.publication_lock(record.scope):
                # request.done is not a business event, but its outcome must
                # survive the same detach as the stream it completes.
                record.completion = {"ok": ok, "error": error[:4096], "delivered": delivered}
                current = self._bridge.holder.generation
                conn = self._bridge.holder.conn
                if conn is None or record.delivery_generation not in {None, current}:
                    logger.info(
                        "[Worker] completion_retained request_id=%s dispatch_id=%s generation=%s current=%s reason=%s",
                        request_id, dispatch_id, generation, current,
                        "no_ipc" if conn is None else "delivery_generation_changed",
                    )
                    return
                try:
                    await self._done(conn, request_id, generation=current, dispatch_id=dispatch_id,
                                     ok=ok, error=error, delivered=delivered,
                                     completion_ack_required=record.awaiting_completion_ack)
                except (OSError, RuntimeError):
                    logger.info(
                        "[Worker] completion_retained reason=ipc_send_failed "
                        "request_id=%s dispatch_id=%s generation=%s",
                        request_id, dispatch_id, current,
                    )
            return
        if generation != self._bridge.holder.generation:
            logger.info(
                "[Worker] dropped request.done request_id=%s generation=%s current=%s",
                request_id,
                generation,
                self._bridge.holder.generation,
            )
            return
        conn = self._bridge.holder.conn
        if conn is None:
            logger.warning("[Worker] completion_not_sent reason=no_ipc request_id=%s dispatch_id=%s generation=%s",
                           request_id, dispatch_id, generation)
            return
        try:
            await self._done(
                conn,
                request_id,
                generation=generation,
                ok=ok,
                error=error,
                delivered=delivered,
                dispatch_id=dispatch_id,
            )
        except (OSError, RuntimeError):
            logger.warning(
                "[Worker] completion_not_sent reason=ipc_send_failed request_id=%s dispatch_id=%s generation=%s",
                request_id, dispatch_id, generation,
            )

    async def _done(
        self,
        conn: IpcConnection,
        request_id: str,
        *,
        generation: int,
        ok: bool,
        error: str = "",
        delivered: bool = False,
        dispatch_id: str = "",
        completion_ack_required: bool = False,
    ) -> None:
        await conn.send(
            {
                "kind": KIND_REQUEST_DONE,
                "request_id": request_id,
                "generation": generation,
                "ok": ok,
                "error": error,
                "delivered": delivered,
                "dispatch_id": dispatch_id,
                **({"completion_ack_required": True, "worker_instance": self._bridge.events.instance}
                   if completion_ack_required else {}),
            }
        )
        logger.info("[Worker] completion_sent request_id=%s dispatch_id=%s generation=%s ok=%s delivered_to_gateway=%s",
                    request_id, dispatch_id, generation, ok, delivered)

    async def _cancel_response(self, request: AgentRequest, generation: int, dispatch_id: str) -> None:
        from jiuwenswarm.common.schema.agent import AgentResponse
        from jiuwenswarm.server.front.protocol import encode_response
        token = begin_request_dispatch(dispatch_id)
        gen_token = begin_request_generation(generation)
        try:
            response = AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                                     ok=True, payload={"event_type": "chat.interrupt_result",
                                                       "success": True, "queued": True},
                                     metadata=request.metadata)
            await self._bridge.send(json.dumps(encode_response(response, response_id=request.request_id)))
            await self._finish(generation, request.request_id, ok=True, error="", delivered=True,
                               dispatch_id=dispatch_id)
        except Exception as exc:
            await self._finish(generation, request.request_id, ok=False, error=str(exc), delivered=False,
                               dispatch_id=dispatch_id)
        finally:
            end_request_dispatch(token)
            end_request_generation(gen_token)
            self._bridge.events.finish(dispatch_id)

    async def _subscribe(self, message: dict[str, Any], conn: IpcConnection, generation: int) -> None:
        # Publish replay before later live events. IPC reads continue in the
        # service task, so acknowledgements and cancel cannot deadlock replay.
        request = load_agent_request(message.get("payload") or {})
        async with self._bridge.publication_lock(request_scope(request)):
            if self._bridge.holder.generation != generation:
                return
            await self._subscribe_locked(message, conn, generation)

    def _retire_resolved_question(
        self, runtime: Any, session_id: str, control_id: str, execution_id: str, record: DispatchRecord,
    ) -> None:
        pending = record.interactions.get(control_id)
        pending_execution = (pending.get("execution_id") or record.last_execution_id) if pending else ""
        # An old frame cannot retire a newer question reusing its control id.
        if pending_execution != execution_id:
            return
        snapshot_getter = getattr(runtime, "get_session_snapshot", None)
        if not callable(snapshot_getter):
            return
        state = snapshot_getter(session_id)
        if state is None:
            return
        executions = self._record_executions(record, state.executions)
        # Recovery also rejects temporarily claimed controls. Keep their
        # question bodies until delivery succeeds, so a failure can retry.
        if any(control_id in item.waiting_control_ids for item in executions if not item.state.terminal):
            return
        record.interactions.pop(control_id, None)
        if not record.active:
            self._bridge.events.finish(record.dispatch_id)

    def _question_recovery_filter(
        self, request: AgentRequest, snapshot: dict[str, Any], frames: list[dict[str, Any]],
    ) -> Callable[[dict[str, Any]], bool]:
        runtime_getter = getattr(self._runtime, "_execution_runtime", None)
        runtime = runtime_getter() if callable(runtime_getter) else self._runtime
        resolve = getattr(runtime, "recoverable_control", None)
        session_id = request.params.get("session_id") or request.session_id or ""

        def question(body: Any, event: str | None = "") -> dict[str, Any] | None:
            return _question_body_matches(body, event)

        def owner(body: dict[str, Any], dispatch_id: str) -> tuple[int, str, str] | None:
            if not callable(resolve):
                snapshot["recovery_pending"] = True
                snapshot["recovery_reason"] = "control_authority_unavailable"
                return None
            record = self._bridge.events.records.get(dispatch_id)
            execution_id = body.get("execution_id") or (record.last_execution_id if record else "")
            control_id = str(body.get("interaction_id") or body.get("control_id") or body.get("request_id") or "")
            if not execution_id or not control_id:
                snapshot["recovery_pending"] = True
                snapshot["recovery_reason"] = "control_owner_unavailable"
                return None
            current = resolve(session_id, control_id, execution_id)
            if current is None and record is not None:
                self._retire_resolved_question(runtime, session_id, control_id, execution_id, record)
            return (current.generation, current.execution_id, control_id) if current else None

        # Use all retained scoped frames to select the latest current question,
        # even when that version lies before the requested replay cursor.
        latest = {}
        for frame in frames:
            wire = frame["payload"]
            body = question(wire.get("body") or wire.get("payload") or {}, wire.get("response_kind"))
            key = owner(body, frame["dispatch_id"]) if body is not None else None
            if key is not None:
                latest[key] = frame

        seen = set()
        for dispatch in reversed(snapshot["dispatches"]):
            pending = []
            for body in dispatch["pending_interactions"]:
                item = question(body)
                if item is None:
                    pending.append(body)
                    continue
                key = owner(item, dispatch["dispatch_id"])
                newest = latest.get(key)
                if key is None or key in seen:
                    continue
                if newest is not None and newest["dispatch_id"] != dispatch["dispatch_id"]:
                    continue
                seen.add(key)
                pending.append(body)
            dispatch["pending_interactions"] = pending

        def include(frame: dict[str, Any]) -> bool:
            wire = frame["payload"]
            body = question(wire.get("body") or wire.get("payload") or {}, wire.get("response_kind"))
            if body is None:
                return True
            key = owner(body, frame["dispatch_id"])
            return key is not None and latest.get(key) is frame

        return include

    async def _subscribe_locked(self, message: dict[str, Any], conn: IpcConnection, generation: int) -> None:
        request = load_agent_request(message.get("payload") or {})
        if message.get("dispatch_id"):
            await self._resume_dispatch_locked(message, request, conn, generation)
            return
        after = max(0, int(message.get("after") or 0))
        state = self._runtime_session_state(request, across_channels=True)
        team_running = None
        snapshot = self._bridge.events.snapshot(request, after=after)
        scope = request_scope(request)
        # The session execution projection is the only busy authority. A
        # session without facts has never admitted an execution here, so its
        # snapshot falls back to idle; memory records and the runtime ledger
        # only shape delivery details below.
        snapshot["is_processing"] = False
        if message.get("worker_instance") not in {None, "", self._bridge.events.instance}:
            snapshot["history_required"] = True
            snapshot["interrupted"] = True
            after = 0
        if state is not None:
            allowed = {item["request_id"] for item in snapshot["dispatches"]}
            executions = [asdict(item) for item in state.executions
                          if item.request_id in allowed or item.root_request_id in allowed]
            heartbeat_start = getattr(self._runtime, "heartbeat_start", None)
            if request.channel_id == "web" and callable(heartbeat_start):
                for item in executions:
                    if item["work_kind"] == "heartbeat" and item["state"] == "running":
                        item["heartbeat_start"] = heartbeat_start(item["request_id"])
            snapshot["executions"] = json.loads(
                json.dumps(
                    executions, default=lambda value: (
                        value.value if isinstance(value, Enum)
                        else sorted(value) if isinstance(value, frozenset) else str(value)
                    )
                )
            )
            ongoing = [item for item in state.executions if not item.state.terminal]
            waiting = {control_id for item in ongoing for control_id in item.waiting_control_ids}
            for record in self._bridge.events.records.values():
                if record.scope != request_scope(request):
                    continue
                record.interactions = {key: value for key, value in record.interactions.items()
                                       if key in waiting or value.get("event_type") == "chat.ask_user_question"}
            snapshot["dispatches"] = self._bridge.events.snapshot(request, after=after)["dispatches"]
        from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant

        with bind_control_tenant(request):
            projection = SessionExecutionStateStore().get(
                str((request.params or {}).get("session_id") or request.session_id or "")
            )
        if projection is not None:
            snapshot.update({
                "is_processing": projection.is_processing,
                "revision": projection.revision,
                "has_unfinished": projection.has_unfinished,
                "execution_id": projection.execution_id,
                "execution_state": projection.state,
                "execution_reason": projection.reason,
            })
        # Copy the replay before the first await: other scopes can publish and
        # evict journal frames while this scope's snapshot is being delivered.
        needs_questions = message.get("subscribe") or any(
            item["pending_interactions"] for item in snapshot["dispatches"]
        )
        frames = self._bridge.events.replay(request, after=0) if needs_questions else []
        include = self._question_recovery_filter(request, snapshot, frames)
        frames = [frame for frame in frames if frame["sequence"] > after] if message.get("subscribe") else []
        with log_request_scope(request.session_id, request.request_id):
            logger.info(
                "[Worker] session_snapshot worker_instance=%s pid=%s generation=%s query_id=%s "
                "session_id=%s request_id=%s channel_id=%s is_processing=%s "
                "runtime_available=%s after=%s cursor=%s history_required=%s replay_count=%s records=%s",
                self._bridge.events.instance, os.getpid(), generation, message.get("query_id"),
                request.session_id, request.request_id, request.channel_id, snapshot["is_processing"],
                state is not None, after, snapshot.get("cursor"),
                snapshot.get("history_required"), len(frames),
                [{"request_id": record.request.request_id, "dispatch_id": record.dispatch_id,
                  "active": record.active, "is_processing": record.is_processing,
                  "terminal_settles_turn": record.terminal_settles_turn}
                 for record in self._bridge.events.records.values()][:32],
            )
        await conn.send({"kind": KIND_SNAPSHOT, "query_id": message.get("query_id"),
                         "generation": generation, "payload": snapshot})
        await self._bridge.replay(frames, generation, include=include)
        if message.get("subscribe"):
            for record in self._bridge.events.records.values():
                if record.scope == scope and record.request.is_stream:
                    record.delivery_generation = generation

    async def _resume_dispatch_locked(
        self, message: dict[str, Any], request: AgentRequest, conn: IpcConnection, generation: int,
    ) -> None:
        """Resume delivery of one accepted stream without dispatching it again."""
        dispatch_id = str(message["dispatch_id"])
        after = max(0, int(message.get("after") or 0))
        record = self._bridge.events.records.get(dispatch_id)
        error = ""
        if message.get("worker_instance") != self._bridge.events.instance:
            error = "runtime worker changed during stream recovery"
        elif record is None or record.scope != request_scope(request) or not record.request.is_stream:
            error = "runtime worker no longer retains the original stream"
        elif after < record.expired_sequence:
            error = "runtime worker stream replay expired; reload session history"
        snapshot = {"worker_instance": self._bridge.events.instance,
                    "dispatch_id": dispatch_id, "recovery_error": error}
        log = logger.warning if error else logger.info
        log("[Worker] stream_resume request_id=%s session_id=%s dispatch_id=%s query_id=%s "
            "generation=%s worker_instance=%s after=%s result=%s reason=%s",
            request.request_id, request.session_id, dispatch_id, message.get("query_id"),
            generation, self._bridge.events.instance, after, "rejected" if error else "accepted", error or "none")
        if not error:
            state = self._bridge.events.snapshot(request, after=after)
            frames = self._bridge.events.replay(request, after=0)
            include = self._question_recovery_filter(request, state, frames)
            frames = [frame for frame in frames
                      if frame["dispatch_id"] == dispatch_id and frame["sequence"] > after]
            await self._bridge.replay(frames, generation, include=include)
        # The snapshot acknowledges replay, not merely a socket attachment.
        # The publication lock keeps later live output and completion behind it.
        await conn.send({"kind": KIND_SNAPSHOT, "query_id": message.get("query_id"),
                         "generation": generation, "payload": snapshot})
        if error:
            return
        record.delivery_generation = generation
        if record.completion is not None:
            result = record.completion
            await self._done(conn, str(record.request.request_id or ""), generation=generation,
                             dispatch_id=dispatch_id, ok=result["ok"], error=result["error"],
                              delivered=result["delivered"],
                              completion_ack_required=record.awaiting_completion_ack)

    def _replayed_question_expired(self, record: "DispatchRecord", body: dict[str, Any]) -> bool:
        """待重放提问帧是否已失效——按 control 本体有效性判定，与
        ``_question_recovery_filter`` 的 authority 同源（``recoverable_control``）。

        ``record.interactions`` 是混合交互字典（waiting 控制集 ∪ 提问帧），非空≠
        提问在飞：残留其它控制时旧粗启发式会把已终结提问误判在飞重投
        （openjiuwen-AIReview 9722 id=200409667——与 9707 authority 判定分叉的移植
        修复）。authority/标识不可达时回退旧启发式（字典空判），保守维持原重放行为。
        """
        runtime_getter = getattr(self._runtime, "_execution_runtime", None)
        runtime = runtime_getter() if callable(runtime_getter) else self._runtime
        resolve = getattr(runtime, "recoverable_control", None)
        control_id = str(body.get("interaction_id") or body.get("control_id")
                         or body.get("request_id") or "")
        execution_id = str(body.get("execution_id") or record.last_execution_id or "")
        if not callable(resolve) or not control_id or not execution_id:
            return not record.interactions
        session_id = (str(record.scope[4]) if len(record.scope) > 4
                      else str(record.request.session_id or ""))
        return resolve(session_id, control_id, execution_id) is None

    async def _subscribe_by_id(self, message: dict[str, Any], conn: IpcConnection, generation: int) -> None:
        """P6 身份型重放：按台账身份键反查单请求保留帧并回放（携 wire_id 回执链）。

        反查键=(scope[:4], request_id)（与 ``WorkerEventStore._active`` 同键构造）；
        miss → status=miss；worker_instance 不匹配（worker 重启丢保留帧）→
        status=history_required；命中 → status=ok 后逐帧 KIND_WIRE 回放。
        supervisor 侧对 miss/history_required 转占位卡路径。
        """
        rid = str(message.get("request_id") or "")
        identity = message.get("payload") if isinstance(message.get("payload"), dict) else {}
        after = max(0, int(message.get("after") or 0))
        query_id = message.get("query_id")

        async def _reply(status: str, **extra: Any) -> None:
            frame: dict[str, Any] = {"kind": KIND_SUBSCRIBE_BY_ID, "query_id": query_id,
                                     "request_id": rid, "status": status, "generation": generation}
            frame.update(extra)
            try:
                await conn.send(frame)
            except (OSError, RuntimeError):
                logger.info("[Worker] subscribe_by_id reply lost on IPC detach")

        if not rid:
            await _reply("miss")
            return
        channel = str(identity.get("channel_id") or "")
        user = str(identity.get("user_id") or "")
        # request_scope 真源口径：identity 四元组由 supervisor 台账（request_scope
        # 归一化结果）透传，open_id 私改回落会造成两口径各自演化（atomgit 08:27 评）。
        app = str(identity.get("app_id") or "")
        agent_ref = identity.get("agent_ref")
        if agent_ref is not None and not isinstance(agent_ref, str):
            agent_ref = json.dumps(agent_ref, sort_keys=True, default=str)
        agent_ref_json = agent_ref or json.dumps(
            {"mode": "agent", "id": "default"}, sort_keys=True, default=str)
        identity_key = (channel, user, app, str(agent_ref_json), rid)

        record: DispatchRecord | None = None
        dispatch_hint = str(message.get("dispatch_id") or "")
        hinted = self._bridge.events.records.get(dispatch_hint) if dispatch_hint else None
        if hinted is not None and (*hinted.scope[:4], str(hinted.request.request_id or "")) == identity_key:
            record = hinted
        if record is None:
            for candidate in reversed(self._bridge.events.records.values()):
                if (*candidate.scope[:4], str(candidate.request.request_id or "")) == identity_key:
                    record = candidate
                    break
        if record is None:
            # 反查 miss：记录已完成被修剪或键不符 → supervisor 转占位卡路径。
            await _reply("miss")
            return
        if message.get("worker_instance") not in {None, "", self._bridge.events.instance}:
            # worker 重启过（保留帧已失）：supervisor 直接占位卡，不做全量 history 重放。
            await _reply("history_required", dispatch_id=record.dispatch_id)
            return
        # 重放帧与该 scope 的实时帧共用发布锁（同 _subscribe 重放先例）：先持锁再判
        # 缺口并取快照、逐帧 send——缺口判定留在锁外会有 TOCTOU 窗口（检查与取帧
        # 之间并发 append 淘汰保留帧，静默跳帧）；同锁保证重放与实时帧对同一 scope
        # 的到达顺序有全序。
        async with self._bridge.publication_lock(record.scope):
            # 回执前复校验 generation/连接：连接已换代则不回执不重放——
            # 空帧集也回 ok 会把「未送达」记账成已送达（atomgit 9722 id=199769146-④）。
            if self._bridge.holder.generation != generation or self._bridge.holder.conn is None:
                return
            if self._bridge.events.replay_gapped(
                    record.scope, rid, after, dispatch_id=record.dispatch_id):
                # 该请求自身的保留帧已被淘汰至游标之下：重放会静默跳帧，
                # status=ok 会掩盖缺口 → supervisor 占位卡路径。水位按
                # (scope, request_id) 判定，别的请求的淘汰不误报本请求缺口。
                await _reply("history_required", dispatch_id=record.dispatch_id)
                return
            # 按 dispatch 代次过滤：record 是当前轮的派发记录，上一轮残留帧
            # （同 rid 重登记/reap 后新轮）不得随身份型重放回流（200876804）。
            frames = self._bridge.events.replay_by_request(
                record.scope, rid, after=after, dispatch_id=record.dispatch_id)
            # ok 回执先行是 test_e 锁定的契约：supervisor 对 ok 零消费（只处理
            # miss/history_required），重放中断的兜底＝supervisor sweep 重试＋
            # 占位卡到期，不依赖 ok 语义（atomgit 06:53 评「ok 记成成功」前提
            # 不成立，回执时序维持原契约）。
            await _reply("ok", dispatch_id=record.dispatch_id, count=len(frames))
            for index, frame in enumerate(frames):
                if self._bridge.holder.generation != generation or self._bridge.holder.conn is None:
                    return
                payload = frame["payload"]
                if isinstance(payload, dict):
                    qbody = _question_frame_body(payload)
                    if qbody is not None and self._replayed_question_expired(record, qbody):
                        # 失效提问卡不随重放重投（authority＝recoverable_control 按
                        # control 逐个判，残留其它控制交互不再误判在飞；
                        # openjiuwen-AIReview 9722 id=200409667＝9707 判定同源化移植，
                        # 承接 atomgit id=200378287、9707 id=199769142-④／06:53 评）。
                        continue
                    # 浅拷贝隔离后注入 replayed 标记：不得写回 event_store 保留帧
                    # （原地写会污染日志对象，其后真实首投被消费侧误认已重放帧——
                    # 恰为本 PR 要修的静默吞回复类失效；atomgit 9722 id=200375260）。
                    payload = {**payload}
                    metadata = dict(payload.get("metadata") or {})
                    runtime_event = dict(metadata.get("runtime_event") or {})
                    runtime_event["replayed"] = True
                    metadata["runtime_event"] = runtime_event
                    payload["metadata"] = metadata
                try:
                    await conn.send({**frame, "payload": payload, "kind": KIND_WIRE,
                                     "wire_id": uuid.uuid4().hex,
                                     "generation": generation, "replayed": True})
                except (OSError, RuntimeError):
                    logger.info("[Worker] subscribe_by_id replay lost on IPC detach")
                    return
                if index % 32 == 0:
                    await asyncio.sleep(0)


def _frame_matches_session(message: dict[str, Any], generation: int) -> bool:
    raw = message.get("generation")
    if raw is None:
        return True
    return isinstance(raw, int) and raw == generation
