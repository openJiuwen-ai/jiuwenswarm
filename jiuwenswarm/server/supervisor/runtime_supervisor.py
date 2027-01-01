# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Manage Runtime Workers. This process does not execute Agent turns."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from os import SEEK_END
from pathlib import Path
from typing import Any

from agent_gateway.common.security.ws_origin import get_header_value

from jiuwenswarm.common.process_identity import (
    ProcessIdentity,
    process_identity_matches,
    validate_process_identity,
)
from jiuwenswarm.common.log_context import log_request_scope
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.supervisor.resident_lifecycle import WorkerShutdownIncomplete
from jiuwenswarm.server.front.protocol import encode_response
from jiuwenswarm.server.ipc.client import (
    connect_with_retry,
    endpoint_is_listening,
    observe_resident_pipe_peer,
    try_connect,
)
from jiuwenswarm.server.ipc.protocol import (
    IpcError,
    IpcSendBusy,
    KIND_GATEWAY_ATTACH,
    KIND_DELIVERY_ACK,
    KIND_GATEWAY_DETACH,
    KIND_HELLO,
    KIND_HEARTBEAT,
    KIND_READINESS,
    KIND_REQUEST,
    KIND_REQUEST_DONE,
    KIND_REQUEST_DONE_ACK,
    KIND_STREAM_RETENTION,
    KIND_SHUTDOWN,
    KIND_SHUTDOWN_DONE,
    KIND_SUBSCRIBE,
    KIND_SUBSCRIBE_BY_ID,
    KIND_SNAPSHOT,
    KIND_WIRE,
    PROTOCOL_VERSION,
    dump_agent_request,
)
from jiuwenswarm.server.ipc.stream import IpcConnection, PipeConnection
from jiuwenswarm.server.ipc.send_budget import SendBudget, wire_size
from jiuwenswarm.server.ipc.loopback import FrontLoopbackListener
from jiuwenswarm.server.ipc.session import FRONT_LOOPBACK, runtime_ipc_mode
from jiuwenswarm.server.lifecycle import Readiness, ReadinessState
from jiuwenswarm.server.supervisor.affinity import SessionAffinity
from jiuwenswarm.server.supervisor.delivery_ledger import (
    DeliveryLedger,
    PLACEHOLDER_FAILED,
    PLACEHOLDER_PENDING_FLUSH,
    PLACEHOLDER_SENT,
    PLACEHOLDER_TERMINAL_STATES,
    build_placeholder_wire,
    wire_event,
)
from jiuwenswarm.server.supervisor.diagnostics import dump_runtime_state
from jiuwenswarm.server.supervisor.identity import WorkerIdentityError
from jiuwenswarm.server.supervisor.worker_process import (
    WorkerProcess,
    default_socket_path,
)
from jiuwenswarm.server.supervisor.worker_registry import WorkerRegistry, WorkerSlot

logger = logging.getLogger(__name__)


def _is_server_push(payload: dict[str, Any]) -> bool:
    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        return False
    from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY

    return bool(metadata.get(E2A_WIRE_SERVER_PUSH_KEY))


_HEARTBEAT_INTERVAL = 10.0
_HEARTBEAT_TIMEOUT = 30.0
_HELLO_TIMEOUT = 10.0
_MAX_WORKER_DIAGNOSTIC_BYTES = 16 * 1024
_RECOVERY_BACKOFF_INITIAL = 30.0
_RECOVERY_BACKOFF_MAX = 300.0
_POST_READY_CRASH_WINDOW = 600.0
_POST_READY_CRASH_LIMIT = 3
_FINAL_SHUTDOWN_TIMEOUT = 30.0
_SNAPSHOT_WAIT_SECONDS = 0.3
_SNAPSHOT_WAIT_ATTEMPTS = 3
_WATCHDOG_INTERVAL = 5.0
_FORWARD_TIMEOUT = 10.0
# P6 交付台账：空闲 deadline（派发接受起算，用户可见帧送达重置）与 sweep 周期。
# sweep 为 Front 生命周期独立任务：不进 _start_side_tasks/_cancel_side_tasks，
# 不随 worker 代际取消，仅 _finish_stop 终止时取消（watchdog 事件循环卡顿时会
# 跳过判定轮，sweep 不挂靠该循环）。
_DELIVERY_IDLE_DEADLINE = 600.0
_DELIVERY_SWEEP_INTERVAL = 30.0
_DELIVERY_EXPIRE_SECONDS = 24 * 3600.0
_MODELS_READY_RETRY_INITIAL = 1.0
_FORWARD_DRAIN_TIMEOUT = 1.0
_COMPLETION_ACK_RETRY_INTERVAL = 1.0
_DISPATCH_PENDING_MESSAGES = 256
_DISPATCH_PENDING_BYTES = 64 * 1024 * 1024
_CANCEL_PENDING_MESSAGES = 8
_CANCEL_PENDING_BYTES = 1024 * 1024
# Transport stays alive (pongs flow) but the Worker's business loop has not
# run: warn once it outlasts a heartbeat window, replace the Worker only when
# the stall is sustained.
_WORKER_STALL_WARN = 30.0
_WORKER_STALL_RESTART = 180.0
_INFLIGHT_RECOVERY_TIMEOUT = 90.0
# A Runtime load that wedges silently keeps the transport and business loop
# healthy: heartbeats flow, refusals answer instantly, and FAILED is never
# reported — so neither the stall watchdog nor a failure frame can see it.
# Give the cold start a generous budget: warn while it overruns, then replace
# the Worker through the same unhealthy-session path as a loop stall.
_WORKER_STARTUP_READY_WARN = 240.0
_WORKER_STARTUP_READY_RESTART = 600.0


def _bounded_stall_context(value: object) -> dict[str, Any]:
    """Keep only diagnostic identity and frame locations, never business payloads."""
    if not isinstance(value, dict):
        return {}

    def text(raw: object, limit: int = 128) -> str:
        if not isinstance(raw, str):
            return ""
        return "".join(char if char.isprintable() else "?" for char in raw[:limit])

    result: dict[str, Any] = {}
    for key in ("operation", "task", "request_id", "session_id", "channel_id", "method", "dispatch_id"):
        if isinstance(value.get(key), str):
            result[key] = text(value[key])
    stack = value.get("stack")
    if isinstance(stack, list):
        frames = []
        for frame in stack[:16]:
            if not isinstance(frame, dict):
                continue
            line = frame.get("line")
            if type(line) is not int or not 0 <= line <= 10_000_000:
                continue
            frames.append({
                "file": text(frame.get("file"), 256),
                "function": text(frame.get("function")),
                "line": line,
            })
        result["stack"] = frames
    return result

_GatewayRoute = tuple[Any, asyncio.Lock]
_ForwardQueue = asyncio.Queue[tuple[dict[str, Any], _GatewayRoute | None, int]]


@dataclass
class _InflightStream:
    payload: dict[str, Any]
    worker: tuple[str, int, ProcessIdentity]
    after: int = 0
    recovery: asyncio.Task[None] | None = None

# Worker restart + fresh Runtime import budget for the reload-driven recovery.
# Gateway unary requests default to a 600s timeout, so blocking one reload
# request for this long stays well inside the caller's patience.
_RECOVERY_TIMEOUT = 90.0

# R-185: execution-plane work requests may auto-recover a FAILED runtime, but
# each FAILED episode gets a bounded number of automatic attempts so a broken
# environment cannot turn user traffic into an endless restart loop. The
# operator-initiated config reload bypasses this budget (documented manual
# recovery path) and any successful AGENT_READY resets it.
_MAX_RECOVERY_ATTEMPTS = 2

# Every detach wait in ``stop`` shares this budget. Front runs inside the
# launcher's shutdown grace; an unbounded wait here turns a normal stop into a
# hard kill that also truncates the runtime trace and the Worker's graceful
# shutdown.
_STOP_BUDGET_SECONDS = 3.0


class WorkerExitUnconfirmed(RuntimeError):
    """The validated Worker may still be exiting after the observation deadline."""


class RuntimeSupervisor:
    """Spawn, health-check, and route execution to the resident Worker.

    Implements the Front ``RuntimeBackend`` protocol. Control-plane RPCs never
    reach this object. Warming requests are owned and queued by the Worker so
    reattachment does not lose them. Execution waits for ``AGENT_READY``.
    """

    def __init__(
        self,
        readiness: Readiness,
        *,
        forwarder: EventForwarder | None = None,
        socket_path: str | None = None,
        host: str = "127.0.0.1",
        port: int = 18092,
        stub: bool = False,
        stub_ready_delay: float = 0.0,
        stub_exit_on_request: bool = False,
        max_restarts: int = 3,
        connect_timeout: float = 30.0,
        recorder: object = None,
    ) -> None:
        self._readiness = readiness
        self._eof_settle_started: float | None = None
        self._forwarder = forwarder
        self._ipc_mode = runtime_ipc_mode()
        if self._ipc_mode == FRONT_LOOPBACK and socket_path is None:
            from jiuwenswarm.common.paths import get_run_dir

            # The loopback listener supplies the actual IPC endpoint.
            socket_path = str(get_run_dir() / "runtime-attached")
        self._socket_path = socket_path or default_socket_path()
        self._launch_generation: int | None = None
        self._host = host
        self._port = port
        self._stub = stub
        self._stub_ready_delay = stub_ready_delay
        self._stub_exit_on_request = stub_exit_on_request
        self._max_restarts = max_restarts
        self._connect_timeout = connect_timeout
        self._recorder = recorder
        self._current_launch: str | None = None
        self._spawn_started_mono: float | None = None
        self._terminal_events: dict[
            tuple[int | None, str | None], set[str]
        ] = {}
        self._failed_events: set[
            tuple[int | None, str | None, int | None]
        ] = set()
        self._affinity = SessionAffinity()
        self._registry = WorkerRegistry()
        self._conn: IpcConnection | None = None
        self._validated_conn: IpcConnection | None = None
        self._process: WorkerProcess | None = None
        self._owns_process = False
        self._worker_pid: int | None = None
        self._worker_create_time: ProcessIdentity | None = None
        self._worker_instance: str | None = None
        self._runtime_loaded = False
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._dispatch_budget = SendBudget(_DISPATCH_PENDING_MESSAGES, _DISPATCH_PENDING_BYTES)
        self._cancel_budget = SendBudget(_CANCEL_PENDING_MESSAGES, _CANCEL_PENDING_BYTES)
        self._failure_history: dict[tuple[str, str], set[asyncio.Task[None]]] = {}
        self._streams: dict[str, _InflightStream] = {}
        self._stream_queries: dict[str, str] = {}
        self._retired_streams: OrderedDict[str, None] = OrderedDict()
        self._completion_acks: dict[str, str] = {}
        self._completion_ack_task: asyncio.Task[None] | None = None
        self._completion_ack_wakeup = asyncio.Event()
        self._routes: dict[str, tuple[Any, asyncio.Lock]] = {}
        self._queries: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._snapshot_send_task: asyncio.Task[None] | None = None
        self._shutdown_done: asyncio.Future[dict[str, Any]] | None = None
        self._gateway_ws: Any = None
        self._gateway_lock: asyncio.Lock | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._side_tasks: list[asyncio.Task[None]] = []
        self._ipc_ready = asyncio.Event()
        self._stopping = False
        self._terminating = False
        self._stop_deadline: float | None = None
        self._fatal = False
        self._fatal_reason = ""
        self._unhealthy_reason = ""
        self._automatic_recovery_task: asyncio.Task[None] | None = None
        self._closing = False
        self._retryable_failure = False
        self._restart_count = 0
        self._recovery_attempts = 0
        self._post_ready_crashes: deque[float] = deque()
        self._worker_reached_ready = False
        self._crash_retry_at = 0.0
        self._generation = 0
        self._models_ready_notification: tuple[int, Any] | None = None
        self._peer_generation: int | None = None
        self._peer_echoes_probe = False
        self._last_rx = 0.0
        self._worker_last_beat = 0.0
        self._worker_beat_received_at = 0.0
        self._worker_stall_context: dict[str, Any] = {}
        self._worker_reports_beat = False
        self._stall_warned_at = 0.0
        self._startup_ready_started: float | None = None
        self._startup_warned_at = 0.0
        self._forward_queue: _ForwardQueue | None = None
        self._forward_started = 0.0
        self._forward_request_id = ""
        self._event_loop_lag = 0.0
        self._observed_loop_lag = 0.0
        self._last_dump_at = 0.0
        self._last_dump_path: Path | None = None
        self._session_lock = asyncio.Lock()
        self._recover_lock = asyncio.Lock()
        # P6 交付台账（Front 生命周期独立，随 supervisor 存续）。
        self._delivery_ledger: DeliveryLedger | None = None
        self._delivery_sweep_task: asyncio.Task[None] | None = None
        self._delivery_replay_routes: set[str] = set()
        self._delivery_replay_route_stamps: dict[str, tuple] = {}
        self._delivery_unrecoverable: set[str] = set()
        self._delivery_replay_retry = False
        self._delivery_replay_lock = asyncio.Lock()
        self._delivery_replay_requested = False
        self._delivery_reloaded = False

    accepts_warming = True

    async def get_runtime_snapshot(self, request: AgentRequest) -> dict[str, Any]:
        logger.info("[Supervisor] snapshot_requested request_id=%s session_id=%s channel_id=%s",
                    request.request_id, request.session_id, request.channel_id)
        conn = self._conn
        if conn is None or self._validated_conn is not conn:
            return self._recovery_pending("worker_disconnected")
        if self._snapshot_send_task is not None and not self._snapshot_send_task.done():
            # Do not queue abandoned observer writes behind a slow native write.
            return self._recovery_pending("snapshot_transport_pending")
        query_id = uuid.uuid4().hex
        logger.info("[Supervisor] snapshot_sending request_id=%s session_id=%s query_id=%s generation=%s",
                    request.request_id, request.session_id, query_id, self._peer_generation)
        future = asyncio.get_running_loop().create_future()
        self._queries[query_id] = future
        resume = (request.params or {}).get("runtime_resume")
        resume = resume if isinstance(resume, dict) else {}
        try:
            after = max(0, int(resume.get("after") or 0))
            sending = asyncio.create_task(self._send_snapshot(conn, {
                "kind": KIND_SUBSCRIBE, "query_id": query_id,
                "generation": self._peer_generation,
                "payload": dump_agent_request(request),
                "subscribe": bool(resume), "after": after,
                "worker_instance": resume.get("worker_instance"),
            }), name="runtime-snapshot-send")
            self._snapshot_send_task = sending
            self._side_tasks.append(sending)
            sending.add_done_callback(self._snapshot_send_done)
            # Observer cancellation must not cancel the native write. Owner
            # cancellation retires the write but leaves this query recoverable.
            done, _ = await asyncio.wait({sending}, timeout=_SNAPSHOT_WAIT_SECONDS)
            if not done:
                logger.info("[Supervisor] runtime snapshot write pending query_id=%s", query_id)
                return self._recovery_pending("snapshot_transport_timeout")
            if sending.cancelled():
                return self._recovery_pending("snapshot_transport_cancelled")
            await sending
            # Retry the wait on the same query. Sending another subscription
            # would replay the journal twice and could race the first recovery.
            for _ in range(_SNAPSHOT_WAIT_ATTEMPTS):
                try:
                    return await asyncio.wait_for(asyncio.shield(future), timeout=_SNAPSHOT_WAIT_SECONDS)
                except asyncio.TimeoutError:
                    if self._conn is not conn:
                        return self._recovery_pending("worker_disconnected")
            logger.warning("[Supervisor] runtime snapshot pending query_id=%s session_id=%s",
                           query_id, request.session_id)
            return self._recovery_pending("snapshot_timeout")
        except (OSError, RuntimeError, ValueError) as exc:
            logger.info("[Supervisor] runtime snapshot unavailable: %s", exc)
            return self._recovery_pending("snapshot_unavailable")
        finally:
            self._queries.pop(query_id, None)
            if not future.done():
                future.cancel()

    async def _send_snapshot(self, conn: IpcConnection, message: dict[str, Any]) -> None:
        try:
            await conn.send(message)
        except (OSError, RuntimeError):
            if self._conn is conn:
                await self._close_failed_connection(conn)
            raise

    def _snapshot_send_done(self, task: asyncio.Task[None]) -> None:
        if self._snapshot_send_task is task:
            self._snapshot_send_task = None
        if task in self._side_tasks:
            self._side_tasks.remove(task)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.warning("[Supervisor] runtime snapshot write failed: %s", type(error).__name__)

    def _recovery_pending(self, reason: str) -> dict[str, Any]:
        logger.info("[Supervisor] snapshot_deferred reason=%s worker_instance=%s generation=%s",
                    reason, self._worker_instance, self._peer_generation)
        return {"recovery_pending": True, "recovery_reason": reason,
                "retry_after_ms": int(_SNAPSHOT_WAIT_SECONDS * 1000),
                "worker_instance": self._worker_instance}

    @property
    def socket_path(self) -> str:
        return self._socket_path

    @property
    def owns_process(self) -> bool:
        return self._owns_process

    @property
    def worker_pid(self) -> int | None:
        return self._worker_pid

    @property
    def worker_instance(self) -> str | None:
        """Stable id from the Worker hello, independent of the launcher pid."""
        return self._worker_instance

    @property
    def runtime_loaded(self) -> bool:
        """True when the connected Worker already has Agent Runtime loaded."""
        return self._runtime_loaded

    @property
    def registry(self) -> WorkerRegistry:
        return self._registry

    def worker_for_session(self, session_id: str | None) -> str:
        return self._affinity.worker_for(session_id)

    # -- runtime trace helpers ------------------------------------------

    def _trace_span(
        self,
        name: str,
        *,
        level: str,
        attributes: dict[str, Any] | None = None,
        outcome: str = "success",
        reason_code: str | None = None,
    ) -> None:
        recorder = self._recorder
        if recorder is None:
            return
        attrs = {key: value for key, value in (attributes or {}).items() if value is not None}
        handle = recorder.start(name, level=level, attributes=attrs)
        end_attrs = (
            {"runtime.reason_code": reason_code} if reason_code else None
        )
        recorder.end(handle, outcome, attributes=end_attrs)

    def _trace_key(self) -> tuple[int | None, str | None]:
        if self._current_launch:
            return (self._worker_pid, self._current_launch)
        return (self._worker_pid, self._worker_instance)

    def _claim_terminal(
        self, event_name: str, key: tuple[int | None, str | None] | None = None
    ) -> bool:
        """Return True the first time *event_name* is seen for *key*."""
        effective = key if key is not None else self._trace_key()
        events = self._terminal_events.setdefault(effective, set())
        if event_name in events:
            return False
        events.add(event_name)
        return True

    def _worker_attrs(
        self, *, launch: str | None = None
    ) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        if self._worker_pid is not None:
            attrs["runtime.worker_pid"] = self._worker_pid
        if self._worker_instance:
            attrs["runtime.worker_instance"] = self._worker_instance
        if self._peer_generation is not None:
            attrs["runtime.generation"] = self._peer_generation
        if launch:
            attrs["runtime.launch"] = launch
        return attrs

    def _exited_owned_process(self) -> bool:
        """Whether the owned child is confirmed exited (attached: never)."""
        process = self._process
        return bool(
            self._owns_process
            and process is not None
            and process.returncode is not None
        )

    def _trace_worker_exit(
        self,
        pid: int | None,
        launch: str | None,
        code: int,
        instance: str | None = None,
    ) -> None:
        key = (pid, launch) if launch else (pid, instance or self._worker_instance)
        if not self._claim_terminal("worker.exited", key):
            return
        attrs: dict[str, Any] = {"runtime.exit_code": code}
        if pid is not None:
            attrs["runtime.worker_pid"] = pid
        if launch:
            attrs["runtime.launch"] = launch
        if instance or self._worker_instance:
            attrs["runtime.worker_instance"] = instance or self._worker_instance
        self._trace_span(
            "worker.exited",
            level="terminal",
            attributes=attrs,
            reason_code="process_exit",
        )

    def _trace_restart(
        self,
        *,
        reason_code: str,
        outcome: str,
        pid: int | None,
        launch: str | None,
        instance: str | None,
        attempt: int,
        backoff_ms: int,
    ) -> None:
        attrs: dict[str, Any] = {"runtime.backoff_ms": max(0, int(backoff_ms))}
        if pid is not None:
            attrs["runtime.worker_pid"] = pid
        if launch:
            attrs["runtime.launch"] = launch
        if instance:
            attrs["runtime.worker_instance"] = instance
        if attempt >= 1:
            attrs["runtime.attempt"] = attempt
        if self._max_restarts >= 1:
            attrs["runtime.budget"] = self._max_restarts
        self._trace_span(
            "worker.restart",
            level="event",
            attributes=attrs,
            outcome=outcome,
            reason_code=reason_code,
        )

    async def run_until_ipc_ready(self) -> None:
        """Connect to a resident Worker, or spawn one, then return."""
        await self._wait_for_current_ipc()
        # A validated Worker can report FAILED before this waiter resumes.
        # Keep Front's recovery endpoint available to repair that live Runtime.
        if self._fatal and self._published_ipc("primary") is None:
            raise RuntimeError(self._fatal_reason or "runtime worker failed to start")

    def _published_ipc(self, worker_id: str) -> IpcConnection | None:
        conn = self._conn
        if conn is not None and self._validated_conn is conn and self._registry.get(worker_id) is not None:
            return conn
        return None

    async def _wait_for_current_ipc(self) -> None:
        if self._stopping or self._closing or self._terminating:
            return
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._supervise(), name="runtime-supervisor")
        if not self._delivery_reloaded:
            self._delivery_reloaded = True
            self._reload_delivery_ledger()
        self._ensure_delivery_sweep()
        while True:
            await self._ipc_ready.wait()
            if self._stopping or self._closing or self._terminating:
                return
            if self._fatal:
                return
            if self._published_ipc("primary") is not None:
                return
            # A waiter may resume after the generation which signalled it retired.
            self._ipc_ready.clear()

    def attach_gateway_connection(self, ws: Any, send_lock: asyncio.Lock) -> None:
        """Remember the Front-owned Gateway socket. The Worker never sees it."""
        self._gateway_ws = ws
        self._gateway_lock = send_lock
        self._ensure_delivery_sweep()
        self._schedule(self._replay_delivery_entries())
        self._schedule(self._notify_gateway(attached=True))
        self._notify_models_when_ready()

    async def on_gateway_disconnect(self, ws: Any, remote: Any) -> None:
        if self._gateway_ws is ws:
            self._gateway_ws = None
            self._gateway_lock = None
        await self._notify_gateway(attached=False, remote=remote)

    @property
    def recovery_budget_exhausted(self) -> bool:
        """True when the per-episode automatic recovery budget is spent.

        Lets admission distinguish "recovery refused because the automatic
        budget ran out" from "recovery attempted but the restart itself
        failed", so user-facing errors can point at the manual recovery path.
        """
        return self._recovery_attempts >= _MAX_RECOVERY_ATTEMPTS

    async def recover_from_failed(
        self,
        timeout: float = _RECOVERY_TIMEOUT,
        operator_initiated: bool = True,
    ) -> bool:
        """Restart a FAILED Worker and wait for ``AGENT_READY``.

        Called by ``ExecutionAdmission`` when a config reload reaches a FAILED
        runtime: reloading config is the operator's "dependencies are fixed,
        try again" signal, so refusing it would leave the AgentServer dead
        until a full process restart. The failed resident Worker is shut down
        even when this supervisor reattached to it — a Worker whose Runtime
        failed to load never retries on its own, so keeping it alive only
        blocks the IPC socket a fresh Worker must claim.

        R-185: execution-plane work requests may also drive the same restart
        (``operator_initiated=False``) so a heavy-load kill does not leave the
        runtime stuck behind the sticky FAILED gate. Those automatic attempts
        are bounded per FAILED episode; the operator reload path is not.
        """
        if self._stopping or self._closing:
            return False
        state = self._readiness.state
        if state is ReadinessState.DRAINING:
            return False
        if state is not ReadinessState.FAILED:
            return bool(self._readiness.snapshot()["agent_ready"])
        if not operator_initiated and self._recovery_attempts >= _MAX_RECOVERY_ATTEMPTS:
            logger.warning(
                "[Supervisor] auto recovery budget exhausted (%d attempts this "
                "FAILED episode); refusing work-request recovery: %s",
                self._recovery_attempts,
                self._fatal_reason or "unknown failure",
            )
            return False
        async with self._recover_lock:
            state = self._readiness.state
            if state is ReadinessState.DRAINING:
                return False
            if state is not ReadinessState.FAILED:
                return bool(self._readiness.snapshot()["agent_ready"])
            if not operator_initiated:
                if self._recovery_attempts >= _MAX_RECOVERY_ATTEMPTS:
                    logger.warning(
                        "[Supervisor] auto recovery budget exhausted (%d attempts "
                        "this FAILED episode); refusing work-request recovery: %s",
                        self._recovery_attempts,
                        self._fatal_reason or "unknown failure",
                    )
                    return False
                self._recovery_attempts += 1
            logger.warning(
                "[Supervisor] %s requested while runtime FAILED; restarting worker: %s",
                "config reload" if operator_initiated else "work request",
                self._fatal_reason or "unknown failure",
            )
            # Hold the session lock so a background restart inside a live
            # supervise loop cannot reattach to the dying Worker socket.
            async with self._session_lock:
                if not await self._terminate_failed_worker():
                    return False
                if self._stopping or self._closing or self._readiness.state is ReadinessState.DRAINING:
                    return False
                # Publish recovery only after retirement succeeded. Refused
                # ownership or an unobserved exit must leave FAILED sticky.
                self._ipc_ready.clear()
                self._worker_reached_ready = False
                self._fatal = False
                self._fatal_reason = ""
                self._restart_count = 0
                self._retryable_failure = False
                self._readiness.mark_recovering("reload requested after runtime failure")
                task = self._loop_task
                if task is not None and not task.done():
                    # The loop is parked in _pump/recv; closing the connection
                    # wakes it into its own restart path.
                    conn = self._conn
                    if conn is not None:
                        self._conn = None
                        self._validated_conn = None
                        try:
                            await conn.close()
                        except Exception:  # noqa: BLE001
                            logger.debug(
                                "[Supervisor] recovery ipc close failed", exc_info=True
                            )
                else:
                    self._loop_task = asyncio.create_task(
                        self._supervise(), name="runtime-supervisor"
                    )
            try:
                recovered = await asyncio.wait_for(
                    self._readiness.wait_agent_ready(), timeout=timeout
                )
                if recovered:
                    # A successful boot ends the FAILED episode: the automatic
                    # recovery budget applies per episode, not per process.
                    self._recovery_attempts = 0
                return recovered
            except asyncio.TimeoutError:
                logger.warning(
                    "[Supervisor] runtime recovery did not reach AGENT_READY in %.0fs",
                    timeout,
                )
                return False

    async def _terminate_failed_worker(self) -> bool:
        """Retire a FAILED Worker; refuse replacement when cleanup cannot be proved."""
        conn = self._conn
        try:
            # Keep the IPC pump alive for shutdown.done. Closing immediately
            # can turn the Worker's acknowledgement into a disconnect and
            # leave a failed resident Worker available for reattachment.
            try:
                await self._shutdown_owned_worker(deadline=time.monotonic() + _FINAL_SHUTDOWN_TIMEOUT)
            except WorkerShutdownIncomplete:
                # The failed process is gone; recovery may start a fresh one.
                logger.warning("[Supervisor] failed Worker exited without complete persistence", exc_info=True)
            except (OSError, RuntimeError):
                logger.warning("[Supervisor] failed Worker retirement refused or incomplete", exc_info=True)
                return False
        finally:
            self._conn = None
            self._validated_conn = None
            if conn is not None:
                try:
                    await conn.close()
                except Exception:  # noqa: BLE001
                    logger.debug("[Supervisor] worker shutdown close failed", exc_info=True)
        self._process = None
        self._owns_process = False
        return True

    async def dispatch_parsed_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock
    ) -> None:
        """Bound requests before payload retention, history I/O or IPC waiting."""
        budget = self._cancel_budget if request.req_method == ReqMethod.CHAT_CANCEL else self._dispatch_budget
        try:
            with budget.reserve() as reservation:
                if request.req_method is not None and request.req_method.value.startswith("assets.publish."):
                    from jiuwenswarm.server.runtime.marketplace.asset_publish_context import (
                        PublishContextError,
                        publish_auth_mode,
                        publish_owner,
                    )

                    try:
                        publish_owner(ws, request.params or {}, mode=publish_auth_mode())
                    except PublishContextError as exc:
                        code = str(exc)
                        await self._emit_error(
                            ws, request, send_lock, code, code=code, persist_worker_error=False,
                        )
                        return
                    # Publish is unary, and its credentials must stay out of stream recovery.
                    request.is_stream = False
                payload = dump_agent_request(request)
                reservation.charge(wire_size(payload, limit=reservation.available_bytes))
                await self._dispatch_admitted_request(ws, request, send_lock, payload)
        except IpcSendBusy as exc:
            # This local admission failure proves that no request was written.
            # It must not close healthy IPC or create an uncertain-send recovery.
            await self._emit_error(ws, request, send_lock, str(exc), code="RUNTIME_QUEUE_FULL",
                                   persist_worker_error=False)

    async def _dispatch_admitted_request(
        self, ws: Any, request: AgentRequest, send_lock: asyncio.Lock, payload: dict[str, Any],
    ) -> None:
        """Forward one execution request and wait until the Worker finishes it."""
        supervise_task = self._loop_task
        started_at = time.perf_counter()
        history_revision = await self._capture_failure_history_revision(request)
        revision_at = time.perf_counter()
        if supervise_task is not None and supervise_task.done():
            await self._emit_error(
                ws, request, send_lock, "runtime worker stopped", history_revision=history_revision,
            )
            return
        worker_id = self._affinity.worker_for(request.session_id)
        logger.info(
            "[Supervisor] request_received source=front request_id=%s session_id=%s channel_id=%s "
            "method=%s worker_id=%s generation=%s",
            request.request_id, request.session_id, request.channel_id,
            request.req_method.value if request.req_method else "", worker_id, self._peer_generation,
        )
        # connect() publishes the transport before hello validates its identity
        # and registers the Worker. Requests must wait for that whole barrier.
        if self._published_ipc(worker_id) is None and not self._fatal:
            try:
                await asyncio.wait_for(self._wait_for_current_ipc(), timeout=self._connect_timeout)
            except asyncio.TimeoutError:
                await self._emit_error(ws, request, send_lock, "runtime worker IPC is still warming",
                                       code="RUNTIME_WARMING")
                return
        if self._stopping or self._closing or self._terminating:
            await self._emit_error(ws, request, send_lock, "AgentServer is shutting down", code="RUNTIME_DRAINING")
            return
        conn = self._published_ipc(worker_id)
        if self._fatal or conn is None:
            await self._emit_error(
                ws, request, send_lock, self._fatal_reason or "runtime worker is not connected",
                code="WORKER_UNSTABLE" if self._crash_retry_at > time.monotonic() else "WORKER_CLOSED",
                history_revision=history_revision,
            )
            return
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        request_id = str(request.request_id or "")
        dispatch_id = uuid.uuid4().hex
        # Connection-level identity forward (P1 gate, Front/Worker split): copy
        # X-Jiuwen-Gateway-Internal from this protocol connection's handshake
        # headers into the IPC envelope so the Worker-side gate can compare it
        # against the shared secret. The value is not validated here — the gate
        # stays the single decision point, so a forged handshake header cannot
        # pass without knowing the secret itself.
        internal_token = (get_header_value(
            getattr(ws, "request_headers", None), "X-Jiuwen-Gateway-Internal"
        ) or "").strip()
        logger.info(
            "[Supervisor] request_sending request_id=%s session_id=%s dispatch_id=%s worker_id=%s "
            "worker_instance=%s generation=%s",
            request_id, request.session_id, dispatch_id, worker_id, self._worker_instance, self._peer_generation,
        )
        worker = self._stream_worker_identity()
        stream = None
        if request_id:
            self._pending[dispatch_id] = future
            self._routes[dispatch_id] = (ws, send_lock)
            if request.is_stream and worker is not None and self._ipc_mode != FRONT_LOOPBACK:
                stream = _InflightStream(payload, worker)
                self._streams[dispatch_id] = stream
        try:
            try:
                send_started_at = time.perf_counter()
                if request_id:
                    # 派发接受时刻登记台账，先于 send——send 后窗口内 worker 回帧
                    # 会因条目缺失被 on_wire_delivered 丢弃（atomgit 09:27 评）。
                    # 计时起点同步落盘，Front 异常退出不丢。
                    self._delivery_register(request, dispatch_id)
                await conn.send(
                    {
                        "kind": KIND_REQUEST,
                        "generation": self._peer_generation,
                        "request_id": request_id,
                        "dispatch_id": dispatch_id,
                        "session_id": request.session_id or "",
                        "worker_id": worker_id,
                        "payload": payload,
                        **({"gateway_internal": internal_token} if internal_token else {}),
                    }
                )
                logger.info("[Supervisor] request_sent request_id=%s dispatch_id=%s generation=%s",
                            request_id, dispatch_id, self._peer_generation)
                sent_at = time.perf_counter()
                logger.debug(
                    "Runtime dispatch request_id=%s failure_history_ms=%.2f route_ms=%.2f ipc_send_ms=%.2f",
                    request_id, (revision_at - started_at) * 1000,
                    (send_started_at - revision_at) * 1000, (sent_at - send_started_at) * 1000,
                )
            except IpcSendBusy:
                raise
            except (OSError, RuntimeError) as exc:
                logger.warning(
                    "[Supervisor] request_send_uncertain request_id=%s dispatch_id=%s "
                    "generation=%s recovery=%s error_type=%s",
                    request_id, dispatch_id, self._peer_generation, stream is not None, type(exc).__name__,
                )
                if stream is None:
                    raise
                # A failed send cannot establish whether the Worker accepted
                # the request. Query its journal after reconnect; never resend.
                self._begin_stream_recovery(dispatch_id, stream)
                await self._close_failed_connection(conn)
            if not request_id:
                logger.warning("[Supervisor] request_wait_skipped reason=empty_request_id dispatch_id=%s session_id=%s",
                               dispatch_id, request.session_id)
                return
            result = await future
            logger.warning(
                "[Supervisor] dispatch_future_settled request_id=%s dispatch_id=%s "
                "ok=%s delivered=%s code=%s error=%r",
                request_id, dispatch_id, result.get("ok"), result.get("delivered"),
                result.get("code"), str(result.get("error"))[:160],
            )
        except IpcSendBusy:
            raise
        except asyncio.CancelledError:
            logger.info("[Supervisor] request_wait_cancelled request_id=%s dispatch_id=%s session_id=%s",
                        request_id, dispatch_id, request.session_id)
            raise
        except Exception as exc:  # noqa: BLE001
            await self._emit_error(
                ws, request, send_lock, f"runtime worker closed: {exc}", history_revision=history_revision,
            )
            return
        finally:
            if self._pending.get(dispatch_id) is future:
                self._pending.pop(dispatch_id, None)
                self._routes.pop(dispatch_id, None)
            self._streams.pop(dispatch_id, None)
            self._stream_queries = {key: value for key, value in self._stream_queries.items()
                                    if value != dispatch_id}
            if stream is not None and stream.recovery is not None:
                stream.recovery.cancel()
                await asyncio.gather(stream.recovery, return_exceptions=True)
        if (
            request_id
            and not result.get("ok", False)
            and not result.get("delivered", False)
        ):
            error = str(result.get("error") or "runtime worker closed")
            await self._emit_error(
                ws,
                request,
                send_lock,
                error,
                code=str(result.get("code") or "WORKER_CLOSED"),
                persist_worker_error=result.get("kind") != KIND_REQUEST_DONE,
                history_revision=history_revision,
            )

    def request_stop(self) -> None:
        """Mark this supervisor as stopping without awaiting the teardown.

        Signal handlers call this synchronously. Without it, a Worker that
        receives Ctrl+C first closes its IPC, the supervising loop treats the
        EOF as a crash, and the restart path terminates a Worker that was
        already shutting down gracefully.
        """
        self._stopping = True
        self._ipc_ready.set()

    async def stop(self, *, terminate_worker: bool = False) -> None:
        """Detach from the Worker so this Front can exit.

        A Worker this supervisor spawned stays running, so the next Front
        reconnects instead of loading Agent Runtime again.

        ``terminate_worker=True`` explicitly exercises lifecycle authority for
        final exit or upgrade, including after a validated reattachment.
        Front-attached mode always shuts down and reaps its Worker.
        """
        await self._cancel_automatic_recovery()
        terminate_worker = terminate_worker or self._ipc_mode == FRONT_LOOPBACK
        conn = self._conn
        deadline = time.monotonic() + _FINAL_SHUTDOWN_TIMEOUT if terminate_worker else None
        self._stop_deadline = deadline
        owned_process = self._process
        if self._validated_conn is None:
            self._stopping = True
            task = self._loop_task
            if task is not None and not task.done():
                task.cancel()
        shutdown_error: Exception | None = None
        if self._ipc_mode == FRONT_LOOPBACK and conn is None:
            # A Worker still authenticating cannot receive shutdown. Cancel
            # bring-up so its listener and partially spawned child are reaped.
            self._terminating = True
            task = self._loop_task
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if terminate_worker:
            self._terminating = True
            try:
                await self._shutdown_owned_worker(deadline=deadline)
            except Exception as exc:  # noqa: BLE001
                shutdown_error = exc
                logger.exception("[Supervisor] final Worker shutdown failed")
        self._stopping = True
        if conn is not None and conn is self._validated_conn and not terminate_worker:
            try:
                await conn.send({"kind": KIND_GATEWAY_DETACH, "remote": "front-stop"})
            except (OSError, RuntimeError):
                logger.info("[Supervisor] gateway detach skipped; worker ipc is down")
        self._owns_process = False
        self._process = None
        self._conn = None
        self._validated_conn = None
        if deadline is None:
            # A detach still needs a bound: a stuck IPC peer must not hold
            # Front past the launcher's shutdown grace.
            deadline = time.monotonic() + _STOP_BUDGET_SECONDS
        cleanup = asyncio.create_task(self._finish_stop(conn))
        done, _ = await asyncio.wait({cleanup}, timeout=max(0.0, deadline - time.monotonic()))
        if cleanup in done:
            await cleanup
        else:
            cleanup.cancel()
            logger.error("[Supervisor] final shutdown deadline exhausted before IPC/task cleanup completed")
        self._ipc_ready.set()
        remaining_process = self._process or owned_process
        has_owned_pid = remaining_process is not None and getattr(remaining_process, "pid", None) is not None
        if (terminate_worker and has_owned_pid
                and getattr(remaining_process, "returncode", 0) is None):
            self._process = remaining_process
            self._owns_process = True
            shutdown_error = shutdown_error or RuntimeError("Owned Worker exit incomplete after final stop")
        if shutdown_error is not None:
            raise shutdown_error

    async def abort_startup(self) -> None:
        """A failed Front startup only stops the process it just spawned."""
        process = self._process if self._owns_process else None
        if self._loop_task is not None and not self._loop_task.done():
            self._loop_task.cancel()
            await asyncio.gather(self._loop_task, return_exceptions=True)
        await self.stop()
        if process is not None:
            await process.stop(timeout=5)

    async def _finish_stop(self, conn: IpcConnection | None) -> None:
        try:
            if conn is not None:
                await conn.close()
        finally:
            try:
                await self._cancel_side_tasks()
                sweep = self._delivery_sweep_task
                if sweep is not None and not sweep.done():
                    sweep.cancel()
                    await asyncio.gather(sweep, return_exceptions=True)
                self._delivery_sweep_task = None
                task = self._loop_task
                if task is not None and not task.done():
                    done, _ = await asyncio.wait({task}, timeout=5.0)
                    if task not in done:
                        task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            finally:
                await self._fail_pending("runtime worker stopped")

    async def _supervise(self) -> None:
        try:
            await self._supervise_sessions()
        finally:
            await self._fail_pending(
                self._fatal_reason or "runtime worker stopped",
                code="WORKER_UNSTABLE" if self._crash_retry_at > time.monotonic() else "WORKER_CLOSED",
            )

    async def _supervise_sessions(self) -> None:
        while not self._stopping:
            try:
                await self._bring_up()
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, WorkerIdentityError):
                    self._fatal = True
                    self._retryable_failure = False
                    self._fatal_reason = str(exc)
                    self._readiness.mark_failed(self._fatal_reason)
                    self._ipc_ready.set()
                if self._ipc_mode == FRONT_LOOPBACK:
                    try:
                        conn, self._conn = self._conn, None
                        if conn is not None:
                            await conn.close()
                        await self._retire_unhealthy_worker()
                    except Exception as cleanup_error:
                        reason = f"attached Worker startup cleanup failed (startup error: {exc}): {cleanup_error}"
                        if (isinstance(cleanup_error, WorkerExitUnconfirmed)
                                and not isinstance(exc, WorkerIdentityError)):
                            self._mark_retryable_failure(reason)
                        else:
                            self._fatal = True
                            self._retryable_failure = False
                            self._fatal_reason = reason
                            self._readiness.mark_failed(reason)
                            self._ipc_ready.set()
                        logger.exception("[Supervisor] attached startup cleanup failed")
                        break
                logger.warning(
                    "[Supervisor] worker bring-up failed: %s",
                    exc if str(exc) else type(exc).__name__,
                )
                if not await self._schedule_restart(str(exc), reason_code="bring_up_failed"):
                    break
                continue
            self._ipc_ready.set()
            try:
                await self._pump()
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Supervisor] worker session ended: %r", exc)
                if not self._stopping and not self._terminating:
                    self._log_diagnostics(repr(exc))
            if self._shutdown_done is not None and not self._shutdown_done.done():
                self._shutdown_done.set_result(
                    {"ok": False, "error": "worker closed before shutdown acknowledgement"}
                )
            if self._stopping or self._terminating:
                await self._fail_pending("runtime worker stopped")
                if self._shutdown_done is not None and not self._shutdown_done.done():
                    self._shutdown_done.set_result(
                        {"ok": False, "error": "worker closed before shutdown acknowledgement"}
                    )
                break
            async with self._session_lock:
                retired_conn = self._conn
                self._conn = None
                self._validated_conn = None
                self._ipc_ready.clear()
                self._registry.mark_ready("primary", ready=False)
                unhealthy_reason = self._unhealthy_reason
                self._unhealthy_reason = ""
                reason = unhealthy_reason or "runtime worker closed"
                exited = self._confirmed_worker_exit()
                if self._worker_reached_ready and not exited and not unhealthy_reason:
                    # Pipe EOF can precede the OS exit observation by a few ticks.
                    # Confirm exit before classifying a resident disconnect as a crash.
                    for _ in range(5):
                        await asyncio.sleep(0.05)
                        exited = self._confirmed_worker_exit()
                        if exited:
                            break
                self._eof_settle_started = time.monotonic()
                logger.warning(
                    "[Supervisor] worker_eof_settle pending=%s streams=%s routes=%s "
                    "exited=%s unhealthy=%r fatal=%s worker_instance=%s generation=%s "
                    "t=%.3f",
                    len(self._pending), len(self._streams), len(self._routes),
                    exited, unhealthy_reason, self._fatal,
                    self._worker_instance, self._generation,
                    self._eof_settle_started,
                )
                if exited:
                    await self._reconcile_exited_worker(self._worker_instance)
                if unhealthy_reason or self._ipc_mode == FRONT_LOOPBACK or exited:
                    self._record_post_ready_exit(reason)
                if not self._fatal and self._restart_count >= self._max_restarts:
                    self._mark_retryable_failure(reason)
                if self._fatal:
                    self._readiness.mark_failed(self._fatal_reason or reason)
                    self._ipc_ready.set()
                else:
                    self._readiness.mark_runtime_warming()
                # Complete requests only after publishing the recovery decision.
                # Retirement can take seconds when a blocked loop ignores SIGTERM.
                preserve = set()
                worker_recoverable = (not unhealthy_reason and not exited
                                      and self._ipc_mode != FRONT_LOOPBACK)
                if not self._fatal and worker_recoverable:
                    worker = self._stream_worker_identity()
                    for dispatch_id, stream in self._streams.items():
                        pending = self._pending.get(dispatch_id)
                        if stream.worker == worker and pending is not None and not pending.done():
                            preserve.add(dispatch_id)
                            self._begin_stream_recovery(dispatch_id, stream)
                await self._fail_pending(
                    self._fatal_reason if self._fatal else "runtime worker closed",
                    code="WORKER_UNSTABLE" if self._crash_retry_at > time.monotonic() else "WORKER_CLOSED",
                    preserve=preserve,
                )
                # A failed session owns these tasks and this transport even when
                # its resident Worker remains alive or the restart budget is gone.
                await self._cancel_side_tasks()
                if retired_conn is not None:
                    await self._close_failed_connection(retired_conn)
                if unhealthy_reason or self._ipc_mode == FRONT_LOOPBACK:
                    try:
                        await self._retire_unhealthy_worker()
                    except Exception as exc:  # noqa: BLE001
                        reason = f"unhealthy Worker could not be retired: {exc}"
                        if isinstance(exc, WorkerExitUnconfirmed):
                            # Recovery rechecks the retained identity and exit
                            # before it can elect or spawn a replacement.
                            self._mark_retryable_failure(reason)
                        else:
                            self._fatal = True
                            self._retryable_failure = False
                            self._fatal_reason = reason
                            self._readiness.mark_failed(reason)
                            self._ipc_ready.set()
                        logger.exception("[Supervisor] unhealthy Worker retirement failed")
                        break
                if self._fatal:
                    break
            if not await self._schedule_restart(reason, reason_code="ipc_eof"):
                break

    async def _retire_unhealthy_worker(self) -> None:
        """Reap the validated Worker before replacing its failed session."""
        if self._worker_pid is not None and self._worker_create_time is not None:
            await asyncio.to_thread(
                self._reap_validated_worker, deadline=time.monotonic() + 5.0, terminate=True
            )
        await self._stop_spawned_process()
        self._clear_attached_worker_identity()

    @staticmethod
    def _log_worker_startup_diagnostic(process: WorkerProcess | None) -> None:
        """Report the failed owned launch without forwarding raw output streams."""
        path = getattr(process, "diagnostic_path", None)
        if not isinstance(path, (str, Path)):
            return
        if type(getattr(process, "pid", None)) is not int:
            return
        path = Path(path)
        try:
            with path.open("rb") as stream:
                size = stream.seek(0, SEEK_END)
                stream.seek(max(0, size - _MAX_WORKER_DIAGNOSTIC_BYTES))
                detail = stream.read(_MAX_WORKER_DIAGNOSTIC_BYTES).decode("utf-8", errors="replace")
        except OSError as exc:
            logger.warning("[Supervisor] Worker startup diagnostic unavailable path=%s: %s", path, exc)
            return
        logger.warning("[Supervisor] Worker startup diagnostic path=%s\n%s", path, detail or "<empty>")

    async def _connect_resident(self) -> tuple[dict, Any, ProcessIdentity]:
        """Elect and validate a resident Worker while retaining the startup lock."""
        from jiuwenswarm.server.supervisor.identity import data_scope, deployment_scope
        from jiuwenswarm.server.supervisor.identity_probe import probe_identity
        from jiuwenswarm.server.supervisor.resident_lifecycle import (
            remember_resident_worker,
            retire_unresponsive_worker,
            retire_worker,
            startup_lock,
            wait_for_resident_retirement,
        )

        async with self._session_lock:
            self._validated_conn = None
            self._worker_pid = None
            self._worker_create_time = None
            deadline = time.monotonic() + self._connect_timeout
            async with (startup_lock(self._socket_path, deadline),
                        observe_resident_pipe_peer(self._socket_path) as pipe_peers):
                if self._stopping or self._terminating:
                    raise RuntimeError("Worker startup cancelled by supervisor stop")
                await self._migrate_legacy_workers(deadline=deadline)
                for attempt in range(2):
                    if self._stopping or self._terminating:
                        raise RuntimeError("Worker startup cancelled by supervisor stop")
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Worker election startup deadline exhausted")
                    launch_identity = None
                    existing = None
                    process = None
                    conn = None
                    reattaching = False
                    try:
                        expected = None
                        # A connection starts the Worker's acceptance deadline. Probe
                        # before opening it, including legacy endpoints without a lease.
                        if endpoint_is_listening(self._socket_path) or Path(self._socket_path).exists():
                            expected = (await probe_identity())[0]
                            if self._stopping or self._terminating:
                                raise RuntimeError("Worker startup cancelled by supervisor stop")
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Worker election startup deadline exhausted")
                            existing = await try_connect(self._socket_path, timeout=0.05)
                        conn = existing
                        if self._stopping or self._terminating:
                            raise RuntimeError("Worker startup cancelled by supervisor stop")
                        if existing is not None:
                            reattaching = True
                            self._owns_process = False
                            self._process = None
                            # A reattached Worker was not spawned by this run, so
                            # it has no launch id of ours; stale ids would
                            # mislabel its IPC events.
                            self._current_launch = None
                            self._spawn_started_mono = None
                            logger.info("[Supervisor] reattached to resident runtime worker")
                        elif endpoint_is_listening(self._socket_path):
                            if expected is None:
                                expected = (await probe_identity())[0]
                            if self._stopping or self._terminating:
                                raise RuntimeError("Worker startup cancelled by supervisor stop")
                            if time.monotonic() >= deadline:
                                raise TimeoutError("Worker election startup deadline exhausted")
                            self._owns_process = False
                            self._process = None
                            reattaching = True
                            self._current_launch = None
                            self._spawn_started_mono = None
                            conn = await connect_with_retry(
                                self._socket_path, timeout=max(0.001, deadline - time.monotonic())
                            )
                            existing = conn
                        else:
                            if os.name == "nt":
                                await wait_for_resident_retirement(self._socket_path, deadline=deadline)
                                if self._stopping or self._terminating:
                                    raise RuntimeError("Worker startup cancelled by supervisor stop")
                                if time.monotonic() >= deadline:
                                    raise TimeoutError("Worker election startup deadline exhausted")
                                if endpoint_is_listening(self._socket_path):
                                    raise TimeoutError("Worker IPC lifetime lease is still held")
                            # EOF may precede process exit. Charge a lost ready
                            # resident before replacing it, never for reattachment.
                            self._record_post_ready_exit("resident worker replacement after disconnect")
                            if self._fatal:
                                raise RuntimeError(self._fatal_reason)
                            process = WorkerProcess(
                                self._socket_path, host=self._host, port=self._port,
                                stub=self._stub, stub_ready_delay=self._stub_ready_delay,
                                stub_exit_on_request=self._stub_exit_on_request,
                                recorder=self._recorder,
                            )
                            # Retain the owner before any await can create a child.
                            self._process = process
                            self._owns_process = True
                            self._spawn_started_mono = time.monotonic()
                            await process.spawn()
                            self._current_launch = process.launch
                            # Watch for an exit that happens between spawn and HELLO; the
                            # regular process watcher only starts after HELLO validation.
                            self._side_tasks.append(
                                asyncio.create_task(
                                    self._watch_early_exit(process),
                                    name="runtime-process-watch-early",
                                )
                            )
                            if self._stopping or self._terminating:
                                raise RuntimeError("Worker startup cancelled by supervisor stop")
                            launch_identity = getattr(process, "launch_identity", None)
                            conn = await connect_with_retry(self._socket_path, timeout=self._connect_timeout)
                        self._conn = conn
                        if self._stopping or self._terminating:
                            raise RuntimeError("Worker startup cancelled by supervisor stop")
                        if conn is None:
                            raise ConnectionError("runtime worker ipc missing after bring-up")
                        hello = await asyncio.wait_for(conn.recv(), timeout=_HELLO_TIMEOUT)
                        reattaching = False
                        if self._stopping or self._terminating:
                            raise RuntimeError("Worker startup cancelled by supervisor stop")
                        if not isinstance(hello, dict) or hello.get("kind") != KIND_HELLO:
                            kind = hello.get("kind") if isinstance(hello, dict) else type(hello).__name__
                            raise RuntimeError(f"expected hello, got {kind!r}")
                        protocol = hello.get("protocol")
                        if protocol not in (1, 2, PROTOCOL_VERSION):
                            self._fatal = True
                            self._fatal_reason = "runtime ipc protocol mismatch"
                            raise RuntimeError("runtime ipc protocol mismatch")
                        if (protocol == PROTOCOL_VERSION and hello.get("data_scope") != data_scope()
                                or hello.get("deployment_scope") not in (None, deployment_scope())):
                            self._fatal = True
                            self._fatal_reason = "resident Worker belongs to a different deployment"
                            raise RuntimeError(self._fatal_reason)
                        if bool(hello.get("stub")) != self._stub:
                            self._fatal = True
                            self._fatal_reason = "resident Worker execution profile mismatch"
                            raise RuntimeError(self._fatal_reason)
                        expected = launch_identity or expected
                        if expected is None:
                            raise RuntimeError("Worker launch identity was not prepared before connecting")
                        if protocol != PROTOCOL_VERSION or hello.get("code_identity") != expected:
                            if existing is None or attempt:
                                raise RuntimeError("new Worker build identity did not match its parent")
                            logger.warning("[Supervisor] replacing resident Worker from a different code build")
                            self._worker_reached_ready = False
                            try:
                                await retire_worker(conn, hello, self._socket_path,
                                    deadline=time.monotonic() + _FINAL_SHUTDOWN_TIMEOUT, allow_legacy=True)
                            except WorkerShutdownIncomplete as exc:
                                # Exit and lease release were confirmed. Preserve the
                                # persistence warning while replacing the stale build.
                                logger.warning(
                                    "[Supervisor] resident Worker retired without complete persistence; "
                                    "starting replacement: %s", exc,
                                )
                            except Exception:
                                self._fatal = True
                                self._fatal_reason = "resident Worker replacement failed"
                                raise
                            await conn.close()
                            self._conn = None
                            self._validated_conn = None
                            deadline = time.monotonic() + self._connect_timeout
                            continue
                        from jiuwenswarm.server.supervisor.resident_lifecycle import worker_process

                        try:
                            validated_process, validated_created = worker_process(
                                hello, self._socket_path, allow_legacy=True)
                        except RuntimeError as exc:
                            self._fatal = True
                            self._fatal_reason = str(exc)
                            raise
                        from jiuwenswarm.server.ipc.startup import startup_acceptance

                        await conn.send(startup_acceptance(hello))
                        if isinstance(conn, PipeConnection) and hello.get("deployment_scope") is not None:
                            remember_resident_worker(self._socket_path, hello, validated_created, conn.server_identity)
                        break
                    except (Exception, asyncio.CancelledError) as exc:
                        self._conn = None
                        self._validated_conn = None
                        try:
                            if conn is not None:
                                await conn.close()
                        finally:
                            if process is not None:
                                budget = (5.0 if self._stop_deadline is None else
                                          max(0.0, self._stop_deadline - time.monotonic()))
                                try:
                                    await process.stop(timeout=budget)
                                finally:
                                    if isinstance(exc, Exception):
                                        self._log_worker_startup_diagnostic(process)
                                if (self._process is process
                                        and (process.pid is None or process.returncode is not None)):
                                    self._process = None
                                    self._owns_process = False
                        if os.name != "nt" or not reattaching or attempt:
                            raise
                        if not isinstance(exc, TimeoutError) or self._stopping or self._terminating:
                            raise
                        peer = conn.server_identity if isinstance(conn, PipeConnection) else pipe_peers.peer()
                        if not await retire_unresponsive_worker(
                            self._socket_path, peer, deadline=time.monotonic() + _FINAL_SHUTDOWN_TIMEOUT,
                        ):
                            raise
                        deadline = time.monotonic() + self._connect_timeout
                        continue
        return hello, validated_process, validated_created

    async def _connect_attached(self) -> str | None:
        """Spawn a fresh Worker without endpoint election or reattachment."""
        async with self._session_lock:
            await self._stop_spawned_process()
            self._clear_attached_worker_identity()
            listener = FrontLoopbackListener(timeout=self._connect_timeout)
            process = WorkerProcess(
                self._socket_path, host=self._host, port=self._port,
                stub=self._stub, stub_ready_delay=self._stub_ready_delay,
                stub_exit_on_request=self._stub_exit_on_request, ipc_listener=listener,
                recorder=self._recorder,
            )
            self._process = process
            self._owns_process = True
            self._spawn_started_mono = time.monotonic()
            tasks: list[asyncio.Task] = []
            try:
                await process.spawn()
                self._current_launch = process.launch
                if self._stopping or self._terminating:
                    raise RuntimeError("Worker startup cancelled by supervisor stop")
                self._launch_generation = listener.generation
                accepted = asyncio.create_task(listener.accept(), name="runtime-ipc-accept")
                exited = asyncio.create_task(process.wait(), name="runtime-startup-exit")
                tasks = [accepted, exited]
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if accepted not in done:
                    raise RuntimeError(
                        f"runtime_ipc=front_loopback stage=auth worker exited code={exited.result()}"
                    )
                self._conn = accepted.result()
                return process.launch_identity
            except BaseException as exc:
                if self._conn is not None:
                    await self._conn.close()
                    self._conn = None
                try:
                    await self._stop_spawned_process()
                finally:
                    if isinstance(exc, Exception):
                        self._log_worker_startup_diagnostic(process)
                raise
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await listener.close()

    async def _bring_up(self) -> None:
        # Resident readiness belongs to the process, not its IPC connection.
        # Keep it until exit is confirmed or a replacement is needed.
        if self._ipc_mode == FRONT_LOOPBACK:
            self._worker_reached_ready = False
        await self._cancel_side_tasks()
        if self._ipc_mode == FRONT_LOOPBACK:
            launch_identity = await self._connect_attached()
            conn = self._conn
            if conn is None:
                raise ConnectionError("runtime worker ipc missing after bring-up")
            try:
                hello = await asyncio.wait_for(conn.recv(), timeout=_HELLO_TIMEOUT)
                if not isinstance(hello, dict) or hello.get("kind") != KIND_HELLO:
                    kind = hello.get("kind") if isinstance(hello, dict) else type(hello).__name__
                    raise RuntimeError(f"expected hello, got {kind!r}")
                if hello.get("protocol") != PROTOCOL_VERSION:
                    raise RuntimeError("runtime ipc protocol mismatch")
                if type(hello.get("generation")) is not int or hello["generation"] != self._launch_generation:
                    raise RuntimeError("runtime_ipc=front_loopback stage=hello generation mismatch")
                from jiuwenswarm.server.supervisor.identity import code_identity, data_scope, deployment_scope

                identity = launch_identity or await asyncio.to_thread(code_identity)
                if (hello.get("data_scope") != data_scope() or hello.get("code_identity") != identity
                        or hello.get("deployment_scope") not in (None, deployment_scope())):
                    self._fatal = True
                    self._fatal_reason = "attached Worker belongs to a different deployment or code version"
                    raise RuntimeError(self._fatal_reason)
                if bool(hello.get("stub")) != self._stub:
                    self._fatal = True
                    self._fatal_reason = "attached Worker execution profile mismatch"
                    raise RuntimeError(self._fatal_reason)
                import psutil

                pid = hello.get("pid")
                if type(pid) is not int or pid <= 0:
                    raise RuntimeError("attached Worker returned an invalid PID")
                try:
                    validated_process = psutil.Process(pid)
                    validated_created = validate_process_identity(pid, hello, process=validated_process)
                except psutil.Error as exc:
                    raise RuntimeError(f"attached Worker HELLO pid={pid} process identity failed: {exc}") from exc
                if self._stopping or self._terminating:
                    raise RuntimeError("Worker startup cancelled by supervisor stop")
                from jiuwenswarm.server.ipc.startup import startup_acceptance

                await conn.send(startup_acceptance(hello))
            except BaseException as exc:
                failed_process = self._process
                self._conn = None
                try:
                    await conn.close()
                finally:
                    try:
                        await self._stop_spawned_process()
                    finally:
                        if isinstance(exc, Exception):
                            self._log_worker_startup_diagnostic(failed_process)
                raise
        else:
            hello, validated_process, validated_created = await self._connect_resident()
            conn = self._conn
        self._generation += 1
        peer = hello.get("generation")
        self._peer_generation = peer if isinstance(peer, int) else self._generation
        self._runtime_loaded = bool(hello.get("runtime_loaded"))
        self._peer_echoes_probe = hello.get("heartbeat_probe") is True
        self._last_rx = getattr(conn, "last_received_at", 0.0) or time.monotonic()
        # The hello itself was produced by the Worker's event loop.
        self._worker_last_beat = self._last_rx
        self._worker_beat_received_at = self._last_rx
        self._worker_stall_context = {}
        self._worker_reports_beat = False
        self._stall_warned_at = 0.0
        self._worker_pid = validated_process.pid
        self._worker_create_time = validated_created
        instance = hello.get("instance")
        self._worker_instance = instance if isinstance(instance, str) and instance else None
        from jiuwenswarm.server.ipc.flow_control import FLOW_CAPABILITY

        try:
            if hello.get("ipc_flow_control") != FLOW_CAPABILITY:
                raise RuntimeError(f"runtime Worker must advertise {FLOW_CAPABILITY}")
            await asyncio.wait_for(conn.enable_flow_control(), timeout=10.0)
        except BaseException:
            # A rejected handshake must release its transport before retrying.
            # Keep the validated process identity for attached-worker retirement.
            if self._conn is conn:
                self._conn = None
                self._validated_conn = None
            await self._close_failed_connection(conn)
            raise
        self._validated_conn = conn
        self._registry.upsert(
            WorkerSlot(
                worker_id="primary",
                pid=self._worker_pid,
                socket_path=self._socket_path,
                ready=False,
            )
        )
        if self._owns_process:
            attrs = self._worker_attrs(launch=self._current_launch)
            if self._spawn_started_mono is not None:
                attrs["runtime.elapsed_ms"] = round(
                    (time.monotonic() - self._spawn_started_mono) * 1000.0, 1
                )
            self._trace_span(
                "worker.ipc_ready",
                level="event",
                attributes=attrs,
            )
        else:
            self._trace_span(
                "worker.attach",
                level="event",
                attributes=self._worker_attrs(),
            )
        # Arm the startup-readiness budget before the per-generation watchdog
        # starts ticking; AGENT_READY disarms it via _worker_reached_ready.
        self._startup_ready_started = time.monotonic()
        self._startup_warned_at = 0.0
        self._start_side_tasks()
        if self._worker_instance is not None:
            await conn.send({"kind": KIND_STREAM_RETENTION, "generation": self._peer_generation,
                             "worker_instance": self._worker_instance,
                             "dispatch_ids": sorted(self._retained_dispatch_ids())})
        if self._gateway_ws is not None:
            await conn.send({"kind": KIND_GATEWAY_ATTACH})
        if self._streams or self._completion_acks:
            # Start consuming before subscription writes/replay can fill the
            # bounded receive queue. This sender belongs to this connection.
            self._side_tasks.append(asyncio.create_task(
                self._resume_streams_connected(conn), name="runtime-stream-resubscribe",
            ))

    def _retained_dispatch_ids(self) -> set[str]:
        """Collect live streams and unconfirmed receipts belonging to this Worker."""
        retained: set[str] = set()
        for dispatch_id, stream in self._streams.items():
            if stream.worker is None or stream.worker[0] != self._worker_instance:
                continue
            if dispatch_id not in self._pending or self._pending[dispatch_id].done():
                continue
            retained.add(dispatch_id)
        for dispatch_id, instance in self._completion_acks.items():
            if instance == self._worker_instance:
                retained.add(dispatch_id)
        return retained

    async def _resume_streams_connected(self, conn: IpcConnection) -> None:
        try:
            await self._resume_streams(conn)
        except Exception as exc:  # noqa: BLE001 - observe the connection-owned task
            logger.warning("[Supervisor] stream resubscribe failed: %s", type(exc).__name__)
            if self._conn is conn:
                await self._close_failed_connection(conn)

    async def _close_failed_connection(self, conn: IpcConnection) -> None:
        """Retire broken IPC without discarding the original stream waiters."""
        try:
            await conn.close()
        except Exception:  # noqa: BLE001 - recovery must outlive a broken transport
            logger.debug("[Supervisor] failed IPC close during recovery", exc_info=True)

    def _stream_worker_identity(self) -> tuple[str, int, ProcessIdentity] | None:
        if (not self._worker_instance or self._worker_pid is None
                or self._worker_create_time is None):
            return None
        return self._worker_instance, self._worker_pid, self._worker_create_time

    def _begin_stream_recovery(self, dispatch_id: str, stream: _InflightStream) -> None:
        if stream.recovery is None:
            logger.info(
                "[Supervisor] recovery_started dispatch_id=%s worker=%s after=%s timeout=%s",
                dispatch_id, stream.worker, stream.after, _INFLIGHT_RECOVERY_TIMEOUT,
            )
            stream.recovery = asyncio.create_task(
                self._expire_stream_recovery(dispatch_id, stream), name="runtime-stream-recovery",
            )

    async def _expire_stream_recovery(self, dispatch_id: str, stream: _InflightStream) -> None:
        await asyncio.sleep(_INFLIGHT_RECOVERY_TIMEOUT)
        if self._streams.get(dispatch_id) is stream:
            self._fail_stream_recovery(dispatch_id, "runtime worker stream recovery timed out")

    def _fail_stream_recovery(self, dispatch_id: str, error: str) -> None:
        self._routes.pop(dispatch_id, None)
        self._finish_request({"dispatch_id": dispatch_id, "ok": False, "delivered": False,
                              "error": error, "code": "WORKER_CLOSED"})

    def _retire_stream(self, dispatch_id: str) -> None:
        self._retired_streams[dispatch_id] = None
        if len(self._retired_streams) > 2048:
            self._retired_streams.popitem(last=False)

    async def _resume_streams(self, conn: IpcConnection) -> None:
        # IPC serializes writes. Any failed subscription retires the transport
        # so every preserved stream is retried, including uncertain writes.
        self._stream_queries.clear()
        for dispatch_id, instance in list(self._completion_acks.items()):
            if instance != self._worker_instance:
                self._completion_acks.pop(dispatch_id, None)
            else:
                await self._ack_completion(conn, dispatch_id, instance)
        worker = self._stream_worker_identity()
        for dispatch_id, stream in list(self._streams.items()):
            pending = self._pending.get(dispatch_id)
            if pending is None or pending.done():
                continue
            if stream.worker != worker:
                self._fail_stream_recovery(dispatch_id, "runtime worker changed during stream recovery")
                continue
            if stream.recovery is None:
                continue
            query_id = uuid.uuid4().hex
            self._stream_queries[query_id] = dispatch_id
            logger.info(
                "[Supervisor] resubscribe dispatch_id=%s query_id=%s worker=%s after=%s",
                dispatch_id, query_id, stream.worker, stream.after,
            )
            await conn.send({"kind": KIND_SUBSCRIBE, "generation": self._peer_generation,
                             "query_id": query_id, "dispatch_id": dispatch_id,
                             "payload": stream.payload, "subscribe": True, "after": stream.after,
                             "worker_instance": stream.worker[0]})

    async def _migrate_legacy_workers(self, *, deadline: float) -> None:
        """Retire verified predecessors; unrelated historical IPC cannot block boot."""
        from jiuwenswarm.server.supervisor.worker_process import legacy_socket_paths
        from jiuwenswarm.server.supervisor.resident_lifecycle import retire_worker

        if self._socket_path != default_socket_path():
            return
        for path in legacy_socket_paths():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            connection = await try_connect(path, timeout=min(.05, remaining))
            if connection is None:
                continue
            try:
                remaining = max(0, deadline - time.monotonic())
                hello = await asyncio.wait_for(connection.recv(), timeout=min(.25, remaining))
                await retire_worker(connection, hello, path,
                    deadline=min(deadline, time.monotonic() + _FINAL_SHUTDOWN_TIMEOUT), allow_legacy=True)
            except (OSError, RuntimeError, asyncio.IncompleteReadError) as exc:
                logger.warning("[Supervisor] historical Worker retirement incomplete at %s: %s", path, exc)
            finally:
                try:
                    await asyncio.wait_for(connection.close(), timeout=max(.001, deadline - time.monotonic()))
                except (OSError, RuntimeError, asyncio.IncompleteReadError):
                    logger.warning(
                        "[Supervisor] historical Worker connection cleanup incomplete at %s", path, exc_info=True,
                    )


    async def _pump(self) -> None:
        conn = self._conn
        generation = self._generation
        if conn is None:
            return
        # The IPC receive window bounds queued and currently forwarding frames together.
        queue: _ForwardQueue = asyncio.Queue()
        self._forward_queue = queue
        writer = asyncio.create_task(
            self._forward_messages(queue, generation, conn), name="runtime-gateway-forward"
        )
        try:
            while not self._stopping and self._generation == generation:
                message, credit = await conn.recv_frame(forwarding=True)
                if generation != self._generation or conn is not self._conn:
                    if credit:
                        conn.release_credit(credit)
                    logger.info(
                        "[Supervisor] ipc_filtered reason=connection_replaced "
                        "kind=%s request_id=%s dispatch_id=%s generation=%s current=%s",
                        message.get("kind"), message.get("request_id"), message.get("dispatch_id"),
                        generation, self._generation,
                    )
                    return
                received_at = getattr(conn, "last_received_at", 0.0) or time.monotonic()
                self._last_rx = max(self._last_rx, received_at)
                queued = False
                try:
                    queued = await self._handle(message, received_at=received_at, credit=credit)
                finally:
                    if credit and not queued:
                        conn.release_credit(credit)
                # Buffered IPC reads may not suspend. Give the writer a turn.
                await asyncio.sleep(0)
        except (OSError, RuntimeError):
            # Deliver already-received terminal frames on EOF when possible,
            # but never hold Worker recovery behind an unavailable Gateway.
            if not self._stopping and self._generation == generation:
                # An owned child that is already known to have exited gets a
                # worker.exited span with its exit code; do not steal that
                # evidence with an exit-code-less ipc_lost.
                if (
                    not self._exited_owned_process()
                    and self._claim_terminal("worker.ipc_lost")
                ):
                    self._trace_span(
                        "worker.ipc_lost",
                        level="terminal",
                        attributes=self._worker_attrs(
                            launch=self._current_launch
                        ),
                        outcome="error",
                        reason_code="ipc_eof",
                    )
                try:
                    await asyncio.wait_for(queue.join(), _FORWARD_DRAIN_TIMEOUT)
                except asyncio.TimeoutError:
                    logger.warning(
                        "[Supervisor] Gateway forward drain timed out; queued=%s generation=%s",
                        queue.qsize(),
                        generation,
                    )
            raise
        finally:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)
            if not queue.empty():
                logger.warning(
                    "[Supervisor] forward_queue_discarded reason=ipc_session_ended "
                    "generation=%s count=%s",
                    generation, queue.qsize(),
                )
            while not queue.empty():
                message, _route, credit = queue.get_nowait()
                if credit:
                    conn.release_credit(credit)
                queue.task_done()
                await self._ack_delivery(message, False)
            if self._forward_queue is queue:
                self._forward_queue = None

    async def _forward_messages(self, queue: _ForwardQueue, generation: int, conn: IpcConnection) -> None:
        while not self._stopping and self._generation == generation:
            message, route, credit = await queue.get()
            try:
                if self._stopping or self._generation != generation:
                    logger.info(
                        "[Supervisor] wire_filtered reason=forwarder_stopped "
                        "request_id=%s dispatch_id=%s generation=%s current=%s",
                        message.get("request_id"), message.get("dispatch_id"), generation, self._generation,
                    )
                    return
                if message.get("kind") == KIND_REQUEST_DONE:
                    await self._complete_request(message)
                elif route is not None and self._route_is_current(message, route):
                    await self._forward_wire(message, route=route)
                else:
                    logger.info(
                        "[Supervisor] wire_filtered reason=route_replaced request_id=%s dispatch_id=%s sequence=%s",
                        message.get("request_id"), message.get("dispatch_id"), message.get("sequence"),
                    )
                    await self._ack_delivery(message, False)
            finally:
                if credit:
                    conn.release_credit(credit)
                queue.task_done()

    def _log_diagnostics(self, reason: str) -> None:
        """Keep observation failures out of watchdog and forwarding decisions."""
        try:
            self._write_diagnostics(reason)
        except Exception as exc:  # noqa: BLE001 - diagnostics are best effort
            try:
                logger.warning("[Supervisor] runtime diagnostics unavailable; reason=%s error=%s",
                               reason, type(exc).__name__)
            except Exception:  # noqa: BLE001 - a broken sink must not block recovery
                pass

    @staticmethod
    def _diagnostic_stats(component: Any) -> dict[str, Any]:
        try:
            collect = getattr(component, "diagnostics", None)
            if not callable(collect):
                return {}
            result = collect()
            if not isinstance(result, dict):
                return {"diagnostics_error": "invalid_result"}
            return result
        except Exception as exc:  # noqa: BLE001 - never log exception payloads
            return {"diagnostics_error": type(exc).__name__}

    def _write_diagnostics(self, reason: str) -> None:
        from jiuwenswarm.server.supervisor.diagnostics import process_resources

        now = time.monotonic()
        stderr_path = getattr(self._process, "stderr_path", None)
        snapshot = {
            "reason": reason,
            "observed_at": time.time(),
            "pid": self._worker_pid,
            "worker_instance": self._worker_instance,
            "worker_exit_code": getattr(self._process, "returncode", None),
            "resources": process_resources(self._worker_pid),
            "generation": self._generation,
            "last_rx_age": now - self._last_rx,
            "ipc": self._diagnostic_stats(self._conn),
            "gateway": self._diagnostic_stats(self._forwarder),
            "forward_queued": self._forward_queue.qsize()
            if self._forward_queue is not None
            else 0,
            "forward_request_id": self._forward_request_id,
            "forward_seconds": now - self._forward_started
            if self._forward_started
            else 0.0,
            "event_loop_lag_seconds": max(
                self._event_loop_lag, self._observed_loop_lag
            ),
            "worker_loop_beat_age": now - self._worker_last_beat
            if self._worker_last_beat
            else None,
            "worker_stall_context": self._worker_stall_context,
            "worker_stderr": str(stderr_path) if stderr_path is not None else None,
        }
        logger.warning("[Supervisor] runtime diagnostics: %s", json.dumps(snapshot))
        if now - self._last_dump_at < 10.0:
            return
        self._last_dump_at = now
        try:
            if stderr_path is not None:
                directory = stderr_path.parent
            else:
                from jiuwenswarm.common.paths import get_worker_output_logs_dir

                directory = get_worker_output_logs_dir()
            self._last_dump_path = dump_runtime_state(directory, snapshot)
            self._observed_loop_lag = 0.0
            logger.warning(
                "[Supervisor] runtime diagnostic dump=%s", self._last_dump_path
            )
        except Exception:  # noqa: BLE001
            logger.warning("[Supervisor] runtime diagnostic dump failed", exc_info=True)

    def _route_is_current(self, message: dict[str, Any], route: _GatewayRoute) -> bool:
        payload = message.get("payload") or {}
        request_id = str(message.get("request_id") or payload.get("request_id") or "")
        route_key = str(message.get("dispatch_id") or request_id)
        current = self._routes.get(route_key)
        if current is not None:
            return current[0] is route[0] and current[1] is route[1]
        return _is_server_push(payload) and self._gateway_ws is route[0]

    def _fail_forwarding(self, route_key: str, error: str) -> None:
        # Completion from the Worker cannot turn a failed Gateway delivery
        # into success. Retire its route so queued frames cannot follow an error.
        self._routes.pop(route_key, None)
        self._finish_request(
            {
                "dispatch_id": route_key,
                "ok": False,
                "delivered": False,
                "error": error,
                "code": "GATEWAY_FORWARD_FAILED",
            }
        )

    async def _handle(
        self, message: dict[str, Any], *, received_at: float | None = None, credit: int = 0,
    ) -> bool | None:
        """Return True only when the writer takes ownership of the receive credit."""
        kind = str(message.get("kind") or "")
        self._note_worker_beat(message, received_at=received_at)
        if kind in (KIND_WIRE, KIND_REQUEST_DONE) and not self._accepts_peer_generation(message):
            logger.warning(
                "[Supervisor] dropped %s; stale generation request_id=%s generation=%s current=%s",
                kind, message.get("request_id"), message.get("generation"), self._peer_generation,
            )
            return
        if kind == KIND_WIRE:
            route = self._wire_route(message)
            if route is None:
                await self._ack_delivery(message, bool(message.pop("_http_push_delivered", False)))
            elif self._forward_queue is None:
                await self._forward_wire(message, route=route)
            else:
                self._forward_queue.put_nowait((message, route, credit))
                return True
            return
        if kind == KIND_REQUEST_DONE:
            dispatch_id = str(message.get("dispatch_id") or "")
            pending = self._pending.get(dispatch_id)
            retained_completion = message.get("completion_ack_required") is True and bool(dispatch_id)
            if retained_completion and (pending is None or pending.done()):
                # This request has already terminated at the Front. Its journal
                # release must not wait behind unrelated Gateway output.
                self._queue_completion_release(message)
            elif self._forward_queue is None:
                await self._complete_request(message)
            else:
                self._forward_queue.put_nowait((message, None, credit))
                return True
            return
        if kind == KIND_REQUEST_DONE_ACK:
            dispatch_id = str(message.get("dispatch_id") or "")
            if not self._accepts_peer_generation(message) or message.get("acknowledged") is not True:
                return
            if (message.get("worker_instance") == self._worker_instance
                    and self._completion_acks.get(dispatch_id) == self._worker_instance):
                self._completion_acks.pop(dispatch_id, None)
            return
        if kind == KIND_SNAPSHOT:
            if not self._accepts_peer_generation(message):
                logger.info(
                    "[Supervisor] snapshot_ignored query_id=%s reason=stale_generation generation=%s current=%s",
                    message.get("query_id"), message.get("generation"), self._peer_generation,
                )
                return
            query_id = str(message.get("query_id") or "")
            snapshot = message.get("payload") or {}
            logger.info(
                "[Supervisor] snapshot_received query_id=%s generation=%s worker_instance=%s "
                "is_processing=%s cursor=%s history_required=%s recovery_error=%s waiter_present=%s",
                query_id, message.get("generation"), snapshot.get("worker_instance"),
                snapshot.get("is_processing"), snapshot.get("cursor"), snapshot.get("history_required"),
                bool(snapshot.get("recovery_error")), query_id in self._queries or query_id in self._stream_queries,
            )
            dispatch_id = self._stream_queries.pop(query_id, None)
            if dispatch_id is not None:
                stream = self._streams.get(dispatch_id)
                payload = message.get("payload") or {}
                if stream is not None:
                    if (payload.get("worker_instance") != stream.worker[0]
                            or payload.get("dispatch_id") != dispatch_id
                            or payload.get("recovery_error")):
                        self._fail_stream_recovery(dispatch_id, str(payload.get("recovery_error")
                            or "runtime worker stream recovery identity mismatch"))
                    elif stream.recovery is not None:
                        stream.recovery.cancel()
                        stream.recovery = None
                return
            future = self._queries.get(query_id)
            if future is not None and not future.done():
                future.set_result(message.get("payload") or {})
            return
        if kind == KIND_SHUTDOWN_DONE:
            if self._shutdown_done is not None and not self._shutdown_done.done():
                self._shutdown_done.set_result(message)
            return
        if kind == KIND_READINESS:
            self._apply_readiness(message)
            self._notify_models_when_ready()
            return
        if kind == KIND_HEARTBEAT:
            return
        if kind == KIND_HELLO:
            return
        if kind == KIND_SUBSCRIBE_BY_ID:
            self._delivery_subscribe_by_id_reply(message)
            return
        logger.info("[Supervisor] ignored ipc kind=%s", kind)

    def _wire_route(self, message: dict[str, Any]) -> _GatewayRoute | None:
        payload = message.get("payload")
        if not isinstance(payload, dict):
            logger.warning("[Supervisor] wire_filtered reason=invalid_payload request_id=%s dispatch_id=%s",
                           message.get("request_id"), message.get("dispatch_id"))
            return None
        request_id = str(message.get("request_id") or payload.get("request_id") or "")
        route_key = str(message.get("dispatch_id") or request_id)
        if route_key in self._retired_streams:
            logger.debug("[Supervisor] wire_filtered reason=retired_stream request_id=%s dispatch_id=%s sequence=%s",
                         request_id, route_key, message.get("sequence"))
            return None
        route = self._routes.get(route_key)
        server_push = _is_server_push(payload)
        if route is not None:
            ws, send_lock = route
        elif server_push or payload.get("is_stream"):
            ws, send_lock = self._gateway_ws, self._gateway_lock
            from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY

            payload = dict(payload)
            payload["metadata"] = {**(payload.get("metadata") or {}), E2A_WIRE_SERVER_PUSH_KEY: True}
            message["payload"] = payload
        else:
            logger.warning(
                "[Supervisor] dropped worker wire; no route request_id=%s generation=%s",
                request_id,
                message.get("generation"),
            )
            return None
        if self._forwarder is None or ws is None or send_lock is None:
            if server_push:
                # 企业版没有常驻 WebSocket。事后推送改走本进程的 SSE 环。
                # 调用方看到这个标记后按已送达回执，不再走 WebSocket 转发。
                if self._publish_http_server_push(message["payload"], request_id):
                    message["_http_push_delivered"] = True
                return None
            logger.warning(
                "[Supervisor] dropped worker wire; no Gateway connection request_id=%s",
                request_id,
            )
            return None
        return ws, send_lock

    @staticmethod
    def _publish_http_server_push(payload: dict[str, Any], request_id: str) -> bool:
        """把事后推送放进 Front 的 HttpPushHub。没有 SSE 订阅者时不算送达。"""
        from jiuwenswarm.server.gateway_push.http_hub import get_http_push_hub

        try:
            delivered = get_http_push_hub().publish(payload)
        except Exception:
            logger.warning(
                "[Supervisor] dropped worker wire; HTTP push failed request_id=%s",
                request_id,
                exc_info=True,
            )
            return False
        if delivered <= 0:
            logger.warning(
                "[Supervisor] dropped worker wire; no HTTP push subscriber request_id=%s",
                request_id,
            )
            return False
        logger.info(
            "[Supervisor] wire_delivered via=http_push request_id=%s subscribers=%s",
            request_id,
            delivered,
        )
        return True

    async def _forward_wire(
        self, message: dict[str, Any], *, route: _GatewayRoute
    ) -> None:
        payload = message["payload"]
        request_id = str(message.get("request_id") or payload.get("request_id") or "")
        ws, send_lock = route
        route_key = str(message.get("dispatch_id") or request_id)
        stream = self._streams.get(route_key)
        sequence = message.get("sequence")
        if stream is not None and type(sequence) is int and sequence <= stream.after:
            logger.debug(
                "[Supervisor] wire_filtered reason=duplicate_sequence "
                "request_id=%s dispatch_id=%s sequence=%s after=%s",
                request_id, route_key, sequence, stream.after,
            )
            await self._ack_delivery(message, True)
            return
        self._forward_started = time.monotonic()
        self._forward_request_id = request_id
        delivered = False
        try:
            async with asyncio.timeout(_FORWARD_TIMEOUT):
                delivered = await self._forwarder.send(payload, ws=ws, send_lock=send_lock)
                with log_request_scope(payload.get("session_id"), request_id or None):
                    if delivered is not True:
                        logger.warning(
                            "[Supervisor] wire_not_delivered request_id=%s dispatch_id=%s sequence=%s "
                            "reason=sender_returned_false",
                            request_id, route_key, sequence,
                        )
                    elif (
                        not (payload.get("is_stream") or payload.get("is_complete") is not None)
                        or payload.get("is_complete") is True
                    ):
                        logger.info(
                            "[Supervisor] wire_delivered request_id=%s dispatch_id=%s sequence=%s generation=%s",
                            request_id, route_key, sequence, message.get("generation"),
                        )
                if delivered is True and stream is not None and type(sequence) is int:
                    stream.after = max(stream.after, sequence)
        except asyncio.TimeoutError:
            error = "Gateway forwarding timed out"
            logger.warning(
                "[Supervisor] %s; request_id=%s timeout=%.1fs generation=%s",
                error,
                request_id,
                _FORWARD_TIMEOUT,
                self._generation,
            )
            self._log_diagnostics(error)
            self._fail_forwarding(route_key, error)
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Supervisor] dropped worker wire; Gateway forward failed request_id=%s",
                request_id,
                exc_info=True,
            )
            self._fail_forwarding(route_key, "Gateway forwarding failed")
        finally:
            self._forward_started = 0.0
            self._forward_request_id = ""
            await self._ack_delivery(message, delivered is True)
        self._delivery_note_forward(message, delivered is True)

    def _delivery_note_forward(self, message: dict[str, Any], delivered: bool) -> None:
        """白名单帧送达→重置 deadline 并取消未送达占位；重放路由新清理点。

        清理点为新增代码（非沿用 :413-415 dispatch finally / :1015 _fail_forwarding /
        :1283 _fail_pending 等请求生命周期与失败路径清理）：重放终态
        （chat.final/chat.error）送达或 delivered=False 时 pop 重放路由。
        """
        ledger = self._delivery_ledger
        payload = message.get("payload")
        rid = str(message.get("request_id") or (payload.get("request_id") if isinstance(payload, dict) else "") or "")
        if ledger is not None and isinstance(payload, dict) and rid:
            try:
                if delivered:
                    ledger.on_wire_delivered(request_id=rid, payload=payload)
                # delivered=False：游标不推进——mark_sequence_only 系「传输成功」语义，
                # 失败帧误推进会令重放 after=sequence 永久跳过该帧（CR-2）；
                # 保留在重放窗口内，重连 attach 后重放补投。
            except Exception:
                logger.warning(
                    "[Supervisor] delivery ledger update failed request_id=%s", rid, exc_info=True
                )
        dispatch_id = str(message.get("dispatch_id") or "")
        if not dispatch_id or dispatch_id not in self._delivery_replay_routes:
            return
        terminal = isinstance(payload, dict) and wire_event(payload) in {"chat.final", "chat.error"}
        if delivered and not terminal:
            return
        if not delivered:
            self._delivery_replay_retry = True
        # 新清理点：重放路由用毕即 pop（终态送达或回执链判明失败）。
        # stamp 守卫（atomgit 2026-11-18 #10206）：stamps 与 _routes 失配＝
        # 路由表条目已被在飞请求的新代路由替换，本条旧回执不得误删活路由；
        # 账本两键（stamps/replay_routes）无条件解绑防累积（NH-003），路由表
        # pop 仅在 stamp 等值或历史缺位形态时执行——与
        # _delivery_subscribe_by_id_reply 的成对清理同形。
        cur_stamp = self._delivery_replay_route_stamps.pop(dispatch_id, None)
        self._delivery_replay_routes.discard(dispatch_id)
        if cur_stamp is None or self._routes.get(dispatch_id) == cur_stamp:
            self._routes.pop(dispatch_id, None)

    async def _ack_delivery(self, message: dict[str, Any], delivered: bool) -> None:
        if not delivered:
            logger.warning(
                "[Supervisor] delivery_rejected request_id=%s dispatch_id=%s wire_id=%s "
                "generation=%s sequence=%s",
                message.get("request_id"), message.get("dispatch_id"), message.get("wire_id"),
                message.get("generation"), message.get("sequence"),
            )
        if not message.get("wire_id") or self._conn is None:
            if message.get("wire_id"):
                logger.warning(
                    "[Supervisor] delivery_ack_not_sent reason=no_ipc "
                    "wire_id=%s dispatch_id=%s delivered=%s",
                    message.get("wire_id"), message.get("dispatch_id"), delivered,
                )
            return
        try:
            await self._conn.send({"kind": KIND_DELIVERY_ACK, "wire_id": message["wire_id"],
                                   "generation": message.get("generation"), "delivered": delivered})
        except (OSError, RuntimeError):
            logger.warning(
                "[Supervisor] delivery_ack_not_sent reason=ipc_detached "
                "wire_id=%s dispatch_id=%s delivered=%s",
                message.get("wire_id"), message.get("dispatch_id"), delivered,
            )

    async def _complete_request(self, message: dict[str, Any]) -> None:
        self._finish_request(message)
        if not self._remember_completion_ack(message):
            return
        dispatch_id = message["dispatch_id"]
        instance = message["worker_instance"]
        if self._conn is not None:
            await self._ack_completion(self._conn, dispatch_id, instance)

    def _remember_completion_ack(self, message: dict[str, Any]) -> bool:
        dispatch_id = message.get("dispatch_id")
        instance = message.get("worker_instance")
        if message.get("completion_ack_required") is not True or not self._accepts_peer_generation(message):
            return False
        if not isinstance(dispatch_id, str) or not dispatch_id:
            return False
        if not isinstance(instance, str) or not instance or instance != self._worker_instance:
            return False
        # A receipt permits journal reclamation only after preceding wire frames
        # have been consumed or their request has terminally failed at the Front.
        self._completion_acks[dispatch_id] = instance
        self._completion_ack_wakeup.set()
        return True

    def _queue_completion_release(self, message: dict[str, Any]) -> None:
        if self._remember_completion_ack(message):
            self._start_completion_ack_sender()

    def _start_completion_ack_sender(self) -> None:
        conn = self._conn
        if conn is None or self._stopping or self._closing:
            return
        if self._completion_ack_task is None or self._completion_ack_task.done():
            self._completion_ack_task = asyncio.create_task(
                self._send_completion_acks(conn, self._generation), name="runtime-completion-acks",
            )
            self._side_tasks.append(self._completion_ack_task)

    async def _send_completion_acks(self, conn: IpcConnection, generation: int) -> None:
        # One coalesced sender per connection, independent of both the Gateway
        # writer and receive pump. Duplicate receipts are idempotent at the Worker.
        while not self._stopping and self._conn is conn and self._generation == generation:
            self._completion_ack_wakeup.clear()
            for dispatch_id, instance in list(self._completion_acks.items()):
                if self._conn is not conn or self._generation != generation:
                    return
                if self._completion_acks.get(dispatch_id) != instance:
                    continue
                if instance != self._worker_instance:
                    self._completion_acks.pop(dispatch_id, None)
                    continue
                await self._ack_completion(conn, dispatch_id, instance)
            if self._completion_acks:
                try:
                    await asyncio.wait_for(self._completion_ack_wakeup.wait(),
                                           timeout=_COMPLETION_ACK_RETRY_INTERVAL)
                except asyncio.TimeoutError:
                    pass
            else:
                await self._completion_ack_wakeup.wait()

    async def _ack_completion(self, conn: IpcConnection, dispatch_id: str, instance: str) -> None:
        try:
            await conn.send({"kind": KIND_REQUEST_DONE_ACK, "dispatch_id": dispatch_id,
                             "generation": self._peer_generation, "worker_instance": instance})
        except (OSError, RuntimeError):
            logger.info("[Supervisor] stream completion receipt retained after IPC detach")

    def _accepts_peer_generation(self, message: dict[str, Any]) -> bool:
        raw = message.get("generation")
        return type(raw) is int and raw == self._peer_generation

    def _note_worker_beat(self, message: dict[str, Any], *, received_at: float | None = None) -> None:
        """Track when the Worker's event loop last provably ran.

        Completion receipts come from the I/O loop and prove only transport
        liveness. Heartbeat pongs report the business loop's own stall age.
        Missing fields count as a fresh legacy beat only until this connection
        reports its business loop explicitly. Buffered output cannot clear that
        report or its diagnostic context.
        """
        if message.get("kind") == KIND_REQUEST_DONE_ACK:
            return
        age = message.get("loop_beat_age")
        reported = isinstance(age, (int, float)) and age >= 0
        if self._worker_reports_beat and not reported:
            return
        observed_at = time.monotonic() if received_at is None else received_at
        if observed_at < self._worker_beat_received_at:
            return
        self._worker_beat_received_at = observed_at
        if reported:
            self._worker_reports_beat = True
            self._worker_last_beat = observed_at - float(age)
            self._worker_stall_context = _bounded_stall_context(message.get("loop_stall"))
        else:
            self._worker_last_beat = observed_at
            self._worker_stall_context = {}

    def _finish_request(self, message: dict[str, Any]) -> None:
        # Logs written for this completion carry its request id. A completion
        # message does not name the session.
        with log_request_scope(None, message.get("request_id")):
            self._finish_tracked_request(message)

    def _finish_tracked_request(self, message: dict[str, Any]) -> None:
        dispatch_id = str(message.get("dispatch_id") or message.get("request_id") or "")
        logger.info(
            "[Supervisor] completed dispatch_id=%s request_id=%s generation=%s "
            "ok=%s delivered_to_gateway=%s code=%s waiter_present=%s",
            dispatch_id, message.get("request_id"), message.get("generation"), message.get("ok"),
            message.get("delivered"), message.get("code"), dispatch_id in self._pending,
        )
        future = self._pending.get(dispatch_id)
        # Legacy stubs may omit dispatch_id; only an unambiguous pending route
        # may consume their completion.
        if future is None and not message.get("dispatch_id") and len(self._pending) == 1:
            future = next(iter(self._pending.values()))
        if future is not None and not future.done():
            if not message.get("ok", False) and dispatch_id in self._streams:
                self._retire_stream(dispatch_id)
            future.set_result(message)
        else:
            logger.info("[Supervisor] completion_ignored reason=no_pending_waiter dispatch_id=%s request_id=%s",
                        dispatch_id, message.get("request_id"))

    def _notify_models_when_ready(self) -> None:
        """Invalidate model reads once per ready IPC generation and Gateway."""
        ws, lock = self._gateway_ws, self._gateway_lock
        if self._stopping or self._closing:
            return
        if not self._readiness.snapshot()["agent_ready"] or self._validated_conn is None:
            return
        if self._forwarder is None or ws is None or lock is None:
            return
        notification = (self._generation, ws)
        if self._models_ready_notification == notification:
            return
        self._models_ready_notification = notification
        self._side_tasks.append(asyncio.create_task(
            self._send_models_ready(notification, lock), name="runtime-models-ready",
        ))

    async def _send_models_ready(self, notification: tuple[int, Any], lock: asyncio.Lock) -> None:
        from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

        generation, ws = notification
        connection = self._validated_conn
        delivered = False
        delay = _MODELS_READY_RETRY_INITIAL
        wire = build_server_push_wire({
            "request_id": f"runtime-models-ready-{generation}",
            "channel_id": "web",
            "payload": {"event_type": "models.updated"},
        })
        try:
            while (not self._stopping and not self._closing
                    and generation == self._generation and ws is self._gateway_ws
                    and connection is self._validated_conn and connection is self._conn
                    and self._models_ready_notification == notification
                    and self._readiness.snapshot()["agent_ready"]):
                try:
                    async with asyncio.timeout(_FORWARD_TIMEOUT):
                        delivered = await self._forwarder.send(wire, ws=ws, send_lock=lock)
                    if delivered:
                        return
                except Exception:
                    logger.warning("[Supervisor] ready model invalidation push failed; retrying", exc_info=True)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10.0)
        finally:
            if not delivered and self._models_ready_notification == notification:
                self._models_ready_notification = None

    def _apply_readiness(self, message: dict[str, Any]) -> None:
        state = str(message.get("state") or "")
        reason = str(message.get("reason") or "")
        if state == ReadinessState.AGENT_READY.value:
            if message.get("agent_ready") is False:
                return
            self._fatal = False
            self._restart_count = 0
            self._recovery_attempts = 0
            self._worker_reached_ready = True
            self._registry.mark_ready("primary", ready=True)
            self._readiness.mark_agent_ready()
            logger.info("[Supervisor] runtime worker agent_ready pid=%s", self._worker_pid)
        elif state == ReadinessState.DEGRADED.value:
            if message.get("agent_ready") is not False and (
                self._readiness.snapshot()["agent_ready"] or message.get("agent_ready") is True
            ):
                # Optional failures do not make an execution-ready reconnect fail.
                self._fatal = False
                self._restart_count = 0
                if not self._readiness.snapshot()["agent_ready"]:
                    self._readiness.mark_agent_ready()
                self._worker_reached_ready = True
                self._readiness.mark_degraded()
                self._registry.mark_ready("primary", ready=True)
        elif state == ReadinessState.RUNTIME_WARMING.value:
            self._registry.mark_ready("primary", ready=False)
            if self._readiness.state in {ReadinessState.AGENT_READY, ReadinessState.DEGRADED}:
                self._readiness.mark_runtime_warming()
            self._readiness.note_warmup_retry(reason or "runtime warming")
        elif state == ReadinessState.FAILED.value:
            self._fatal = True
            self._fatal_reason = reason or "runtime worker failed"
            # An explicit FAILED answers the startup budget: the Worker stays
            # alive waiting for a reload-driven recovery, so the wedge
            # watchdog must not retire it for never becoming ready.
            self._startup_ready_started = None
            self._registry.mark_ready("primary", ready=False)
            self._readiness.mark_failed(self._fatal_reason)
            key = (
                self._worker_pid,
                self._worker_instance,
                self._peer_generation,
            )
            if key not in self._failed_events:
                self._failed_events.add(key)
                self._trace_span(
                    "worker.failed",
                    level="terminal",
                    attributes=self._worker_attrs(),
                    outcome="error",
                    reason_code="worker_reported_failed",
                )
        self._readiness.note_runtime_progress(
            runtime_phase=message.get("runtime_phase"),
            capability_readiness=message.get("capability_readiness"),
        )

    def _confirmed_worker_exit(self) -> bool:
        """A live resident's disconnected IPC is not a process crash."""
        if self._process is not None:
            return self._process.returncode is not None
        if self._worker_pid is None or self._worker_create_time is None:
            return False
        import psutil

        try:
            process = psutil.Process(self._worker_pid)
            return (not process_identity_matches(self._worker_pid, self._worker_create_time, process=process)
                    or process.status() in {psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD})
        except psutil.NoSuchProcess:
            return True
        except psutil.AccessDenied:
            return False

    def _record_post_ready_exit(self, reason: str) -> None:
        """Readiness does not forgive repeated exits in the same crash window."""
        if not self._worker_reached_ready:
            return
        self._worker_reached_ready = False
        now = time.monotonic()
        while self._post_ready_crashes and self._post_ready_crashes[0] <= now - _POST_READY_CRASH_WINDOW:
            self._post_ready_crashes.popleft()
        self._post_ready_crashes.append(now)
        if len(self._post_ready_crashes) >= _POST_READY_CRASH_LIMIT:
            self._crash_retry_at = self._post_ready_crashes[0] + _POST_READY_CRASH_WINDOW
            self._mark_retryable_failure(f"runtime worker repeatedly exited after readiness: {reason}")

    def _mark_retryable_failure(self, reason: str) -> None:
        """Publish a transient failure and retry after a bounded cooldown."""
        self._retryable_failure = True
        self._fatal = True
        self._fatal_reason = reason
        self._readiness.mark_failed(reason)
        self._ipc_ready.set()
        task = self._automatic_recovery_task
        if self._max_restarts <= 0 or self._stopping or self._closing:
            return
        if task is None or task.done():
            self._automatic_recovery_task = asyncio.create_task(
                self._recover_after_backoff(), name="runtime-automatic-recovery"
            )

    async def _recover_after_backoff(self) -> None:
        delay = _RECOVERY_BACKOFF_INITIAL
        while not self._stopping and not self._closing:
            delay = max(delay, self._crash_retry_at - time.monotonic())
            logger.warning("[Supervisor] runtime recovery pending; retrying in %.1fs", delay)
            await asyncio.sleep(delay)
            if self._stopping or self._closing or self._readiness.state is not ReadinessState.FAILED:
                return
            try:
                if await self.recover_from_failed():
                    return
            except Exception:  # noqa: BLE001
                logger.exception("[Supervisor] automatic runtime recovery failed")
            if not self._retryable_failure:
                return
            delay = min(_RECOVERY_BACKOFF_MAX, delay * 2)

    async def _cancel_automatic_recovery(self) -> None:
        self._closing = True
        task = self._automatic_recovery_task
        self._automatic_recovery_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _schedule_restart(
        self, reason: str, *, reason_code: str = "ipc_eof"
    ) -> bool:
        if self._stopping or self._terminating or self._fatal:
            self._ipc_ready.set()
            return False
        pid, launch, instance = (
            self._worker_pid,
            self._current_launch,
            self._worker_instance,
        )
        if self._restart_count >= self._max_restarts:
            self._mark_retryable_failure(reason)
            self._trace_restart(
                reason_code="budget_exhausted",
                outcome="error",
                pid=pid,
                launch=launch,
                instance=instance,
                attempt=self._max_restarts,
                backoff_ms=0,
            )
            return False
        self._restart_count += 1
        backoff_ms = int(min(2.0, 0.2 * self._restart_count) * 1000)
        logger.info(
            "[Supervisor] restarting runtime worker (%s/%s): %s",
            self._restart_count,
            self._max_restarts,
            reason,
        )
        self._trace_restart(
            reason_code=reason_code,
            outcome="success",
            pid=pid,
            launch=launch,
            instance=instance,
            attempt=self._restart_count,
            backoff_ms=backoff_ms,
        )
        self._readiness.mark_runtime_warming()
        self._readiness.note_warmup_retry(reason)
        # Ctrl+C reaches the Worker too, and a pending stop-signal callback
        # runs on this loop. Yield once so ``request_stop`` can mark us as
        # stopping before we terminate a Worker that is already exiting: the
        # kill would truncate its graceful shutdown and runtime trace.
        await asyncio.sleep(0)
        if self._stopping:
            self._ipc_ready.set()
            return False
        if self._process is not None and self._process.returncode is not None:
            await self._stop_spawned_process()
        await asyncio.sleep(min(2.0, 0.2 * self._restart_count))
        return True

    async def _fail_pending(
        self, error: str, *, code: str = "WORKER_CLOSED", preserve: set[str] | None = None,
    ) -> None:
        pending = list(self._pending.items())
        preserve = preserve or set()
        logger.warning(
            "[Supervisor] fail_pending reason=%r code=%s candidates=%s preserved=%s",
            error, code, [d for d, _ in pending], sorted(preserve),
        )
        for dispatch_id, future in pending:
            if dispatch_id in preserve:
                continue
            self._pending.pop(dispatch_id, None)
            if not future.done():
                had_stream = dispatch_id in self._streams
                if had_stream:
                    self._retire_stream(dispatch_id)
                future.set_result({"ok": False, "delivered": False, "error": error, "code": code})
                logger.warning(
                    "[Supervisor] dispatch_future_failed dispatch_id=%s code=%s had_stream=%s",
                    dispatch_id, code, had_stream,
                )
        for dispatch_id in list(self._routes):
            if dispatch_id not in preserve:
                self._routes.pop(dispatch_id, None)

    async def _notify_gateway(self, *, attached: bool, remote: Any = None) -> None:
        conn = self._conn
        if conn is None or self._validated_conn is not conn:
            return
        try:
            if attached:
                await conn.send({"kind": KIND_GATEWAY_ATTACH})
            else:
                await conn.send({"kind": KIND_GATEWAY_DETACH, "remote": str(remote)})
        except (OSError, RuntimeError):
            logger.info("[Supervisor] gateway notify skipped; worker ipc is down")

    def _should_persist_worker_error(self, request: AgentRequest, code: str) -> bool:
        """Select Front-observed crashes without treating Worker refusals as crashes."""
        if code not in {"WORKER_CLOSED", "WORKER_UNSTABLE"}:
            return False
        if any((self._closing, self._stopping, self._terminating)):
            return False
        if self._loop_task is not None and self._loop_task.cancelling():
            return False
        if request.req_method != ReqMethod.CHAT_SEND:
            return False
        has_request_id = bool(str(request.request_id or "").strip())
        if not request.session_id or not has_request_id:
            return False
        return not (request.params or {}).get("attach_only", False)

    async def wait_for_failure_history(self, request: AgentRequest) -> None:
        """Keep a refresh after live failure delivery behind that session's commit."""
        from jiuwenswarm.enterprise.tenant.tenant_identity import extract_tenant_key

        if not self._failure_history:
            return
        session_reads = {ReqMethod.HISTORY_GET, ReqMethod.SESSION_GET_METADATA}
        list_reads = {ReqMethod.SESSION_LIST, ReqMethod.PROJECT_GET_SESSIONS,
                      ReqMethod.PROJECT_PINNED_SESSIONS, ReqMethod.PROJECT_GET_CRON_SESSIONS}
        if request.req_method not in session_reads | list_reads:
            return
        tenant = extract_tenant_key(request)
        session_id = (request.params or {}).get("session_id") or request.session_id
        tasks = []
        for (owner, sid), pending in self._failure_history.items():
            if owner != tenant:
                continue
            if request.req_method in session_reads and sid != session_id:
                continue
            tasks.extend(pending)
        if tasks:
            # Cancelling a query must not cancel its durable failure record.
            await asyncio.gather(*(asyncio.shield(task) for task in tasks))

    async def _capture_failure_history_revision(self, request: AgentRequest) -> int | None:
        """Capture lineage before dispatch, away from the error delivery path."""
        from jiuwenswarm.server.supervisor.failure_history_io import run_failure_history_io

        if not self._should_persist_worker_error(request, "WORKER_CLOSED"):
            return None

        def read_revision():
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant
            from jiuwenswarm.server.runtime.session.session_history import get_history_revision

            with bind_control_tenant(request):
                return get_history_revision(request.session_id)

        try:
            async with asyncio.timeout(5.0):
                return await run_failure_history_io(read_revision)
        except Exception:  # noqa: BLE001 - unavailable storage must not reject execution
            logger.warning("[Supervisor] Failure history revision unavailable; request_id=%s",
                           request.request_id, exc_info=True)
            return None

    async def _persist_failure_history(
        self, request: AgentRequest, error: str, code: str, timestamp: float, key: tuple[str, str],
        history_revision: int,
    ) -> None:
        def persist_failure():
            from jiuwenswarm.enterprise.tenant.tenant_identity import bind_control_tenant
            from jiuwenswarm.server.runtime.session.session_history import persist_worker_failure

            with bind_control_tenant(request):
                persist_worker_failure(
                    session_id=request.session_id, request_id=request.request_id,
                    channel_id=request.channel_id, error=error, code=code, timestamp=timestamp,
                    history_revision=history_revision,
                )

        persist_started = time.monotonic()
        try:
            from jiuwenswarm.server.supervisor.failure_history_io import run_failure_history_io

            async with asyncio.timeout(5.0):
                await run_failure_history_io(persist_failure, write=True)
            logger.warning(
                "[Supervisor] failure persistence done request_id=%s duration=%.3fs "
                "history_revision=%s",
                request.request_id, time.monotonic() - persist_started, history_revision,
            )
        except Exception:  # noqa: BLE001 - live failure delivery must survive storage errors
            logger.warning("[Supervisor] Worker failure persistence failed; request_id=%s "
                           "duration=%.3fs", request.request_id,
                           time.monotonic() - persist_started, exc_info=True)
        finally:
            pending = self._failure_history.get(key)
            if pending is not None:
                pending.discard(asyncio.current_task())
                if not pending:
                    self._failure_history.pop(key, None)

    async def _emit_error(
        self,
        ws: Any,
        request: AgentRequest,
        send_lock: asyncio.Lock,
        error: str,
        *,
        code: str = "WORKER_CLOSED",
        persist_worker_error: bool = True,
        history_revision: int | None = 0,
    ) -> None:
        logger.warning("[Supervisor] request_rejected request_id=%s session_id=%s channel_id=%s code=%s",
                       request.request_id, request.session_id, request.channel_id, code)
        failure_task = None
        failure_identity = {}
        if persist_worker_error and history_revision is not None and self._should_persist_worker_error(request, code):
            from jiuwenswarm.enterprise.tenant.tenant_identity import extract_tenant_key

            timestamp = time.time()
            key = (extract_tenant_key(request), request.session_id)
            failure_task = asyncio.create_task(self._persist_failure_history(
                request, error, code, timestamp, key, history_revision,
            ))
            self._failure_history.setdefault(key, set()).add(failure_task)
            failure_identity = {
                "message_id": f"{str(request.request_id).strip()}:worker-error", "timestamp": timestamp,
            }
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": error, "code": code, "session_id": request.session_id,
                     **failure_identity},
            metadata=request.metadata,
            agent_ref=request.agent_ref,
        )
        wire = encode_response(response, response_id=request.request_id)
        wire["session_id"] = request.session_id
        try:
            delivered = False
            if self._forwarder is not None:
                async with asyncio.timeout(_FORWARD_TIMEOUT):
                    delivered = await self._forwarder.send(wire, ws=ws, send_lock=send_lock)
                if not delivered:
                    # send 返回 False（网关已 detach / oversized fallback）而非抛异常时，
                    # 台账条目必须留在 pending：sweep 到期仍发占位卡，错误路径不得
                    # 复刻「静默吞回复」。
                    logger.warning(
                        "[Supervisor] error frame not delivered; placeholder path kept "
                        "request_id=%s",
                        request.request_id,
                    )
            else:
                logger.warning("[Supervisor] rejection_not_sent reason=no_forwarder request_id=%s code=%s",
                               request.request_id, code)
            if (
                delivered
                and self._delivery_ledger is not None
                and request.request_id
            ):
                try:
                    self._delivery_ledger.on_wire_delivered(
                        request_id=request.request_id,
                        payload={"payload": {"event_type": "chat.error"}},
                    )
                except Exception:
                    logger.warning(
                        "[Supervisor] delivery ledger update failed request_id=%s",
                        request.request_id,
                        exc_info=True,
                    )
        except Exception:  # noqa: BLE001
            logger.warning(
                "[Supervisor] Gateway error delivery failed; request_id=%s error=%s",
                request.request_id,
                error,
                exc_info=True,
            )
        finally:
            if failure_task is not None:
                await asyncio.shield(failure_task)

    @staticmethod
    def _schedule(coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        loop.create_task(coro)

    def _delivery_ledger_or_init(self) -> DeliveryLedger | None:
        if self._delivery_ledger is None:
            try:
                self._delivery_ledger = DeliveryLedger(
                    idle_seconds=_DELIVERY_IDLE_DEADLINE,
                    expire_seconds=_DELIVERY_EXPIRE_SECONDS,
                )
            except Exception:
                logger.warning("[Supervisor] delivery ledger init failed", exc_info=True)
        return self._delivery_ledger

    def _delivery_register(self, request: AgentRequest, dispatch_id: str) -> None:
        ledger = self._delivery_ledger_or_init()
        if ledger is None:
            return
        try:
            ledger.register(
                request,
                dispatch_id=dispatch_id,
                worker_instance=self._worker_instance or "",
                deadline=time.time() + _DELIVERY_IDLE_DEADLINE,
            )
        except Exception:
            logger.warning(
                "[Supervisor] delivery ledger register failed request_id=%s",
                request.request_id,
                exc_info=True,
            )

    def _delivery_subscribe_by_id_reply(self, message: dict[str, Any]) -> None:
        """worker 对 KIND_SUBSCRIBE_BY_ID 的回执：miss/history_required → 占位卡路径。"""
        ledger = self._delivery_ledger
        if ledger is None:
            return
        status = str(message.get("status") or "")
        rid = str(message.get("request_id") or "")
        entry = ledger.entry(rid)
        if entry is None:
            return
        if status in {"miss", "history_required"}:
            # 按不可恢复处理：不再重试重放，sweep 到期直接占位卡。
            self._delivery_unrecoverable.add(rid)
            dispatch_id = str(message.get("dispatch_id") or entry.dispatch_id)
            self._delivery_replay_routes.discard(dispatch_id)
            # 与 _delivery_note_forward 清理点成对：pop _routes 防条目与旧
            # gateway socket 引用无界累积（CR-3）。
            stamp = self._delivery_replay_route_stamps.pop(dispatch_id, None)
            if stamp is not None and self._routes.get(dispatch_id) == stamp:
                self._routes.pop(dispatch_id, None)
            logger.info(
                "[Supervisor] replay unrecoverable status=%s request_id=%s",
                status, rid,
            )

    def _reload_delivery_ledger(self) -> None:
        """Front 启动重载台账：按墙钟 deadline 判到期（sweep 执行到期动作）。"""
        ledger = self._delivery_ledger_or_init()
        if ledger is None:
            return
        try:
            count = ledger.load()
        except Exception:
            logger.warning("[Supervisor] delivery ledger reload failed", exc_info=True)
            return
        if count:
            logger.info("[Supervisor] delivery ledger reloaded entries=%s", count)
        if self._ipc_mode == FRONT_LOOPBACK:
            # LOOPBACK 本批不覆盖：启动重载跳过重放，遗留条目当场过期审计（不悬挂）。
            for entry in ledger.entries():
                if entry.placeholder_state not in PLACEHOLDER_TERMINAL_STATES:
                    ledger.transition(entry.request_id, PLACEHOLDER_FAILED,
                                      audit="front_loopback_reload_skip")
            return
        # 非 LOOPBACK：启动重载是重放触发点之一（docstring 声明两处触发点，
        # atomgit 199696791）——重载先于 attach 完成时，attach 处的调度会因
        # ledger 尚为 None 空转，这里补一次真触发；条目保留帧已被淘汰时
        # worker 回 history_required → 占位卡路径，不会静默。
        self._schedule(self._replay_delivery_entries())

    def _ensure_delivery_sweep(self) -> None:
        if self._delivery_sweep_task is not None and not self._delivery_sweep_task.done():
            return
        try:
            self._delivery_sweep_task = asyncio.create_task(
                self._delivery_sweep(), name="delivery-ledger-sweep")
        except RuntimeError:
            self._delivery_sweep_task = None

    async def _delivery_sweep(self) -> None:
        # Front 生命周期独立：仅 _finish_stop 取消；不随 worker 代际（generation
        # 递增、恢复、重启、FAILED）取消。
        while not self._stopping:
            try:
                await self._delivery_sweep_once()
            except Exception:
                logger.warning("[Supervisor] delivery sweep iteration failed", exc_info=True)
            await asyncio.sleep(_DELIVERY_SWEEP_INTERVAL)

    async def _delivery_sweep_once(self) -> None:
        ledger = self._delivery_ledger
        if ledger is None:
            return
        now = time.time()
        for entry in ledger.expired_entries(now):
            ledger.transition(entry.request_id, PLACEHOLDER_FAILED, audit="t+24h_expired_audit")
        ledger.reap_terminal(now)
        ws, lock = self._gateway_ws, self._gateway_lock
        attached = ws is not None and lock is not None
        if attached and self._delivery_replay_retry:
            self._delivery_replay_retry = False
            await self._replay_delivery_entries()
        if self._conn is not None and self._delivery_replay_requested:
            # 延迟重放消费方：前轮 conn 缺席置的标记在此补放——conn 在场时
            # _replay_delivery_entries 自带清位，标记不会滞留（atomgit id=200378287 同批）。
            await self._replay_delivery_entries()
        for entry in ledger.due_entries(now):
            try:
                if not attached:
                    # gateway 未 attach：不在线推，待 attach 后 sweep 周期补推。
                    ledger.transition(entry.request_id, PLACEHOLDER_PENDING_FLUSH)
                    continue
                fresh = ledger.entry(entry.request_id)
                if (fresh is None
                        or fresh.placeholder_state in PLACEHOLDER_TERMINAL_STATES
                        or fresh.deadline > now):
                    # send 前复查：快照到 send 之间两条竞态路径都跳过不发占位卡——
                    # ①真实回复已撤回占位（on_wire_delivered 置 retracted 终态）；
                    # ②活性帧仅重置 deadline（chat.delta 等流式推进，状态仍
                    # pending，复查若只看终态会漏掉此形态误发占位卡）。配合
                    # ledger.transition 终态吸收守卫双保险。多条到期仍逐条 send
                    # （gateway 发送本就共享 send_lock 串行），复查把逐条 10s
                    # 超时窗口内的竞态面清零。
                    continue
                wire = build_placeholder_wire(
                    fresh, reason=ledger.placeholder_reason(fresh))
                delivered = False
                if self._forwarder is not None:
                    try:
                        async with asyncio.timeout(_FORWARD_TIMEOUT):
                            # 占位卡出站与 worker 状态完全无关（FAILED 粘滞态照发）：
                            # 只需网关 socket 在场。
                            delivered = await self._forwarder.send(wire, ws=ws, send_lock=lock)
                    except asyncio.TimeoutError:
                        delivered = False
                    except Exception:  # noqa: BLE001
                        logger.warning(
                            "[Supervisor] placeholder send failed request_id=%s",
                            entry.request_id, exc_info=True,
                        )
                        delivered = False
                if delivered:
                    ledger.transition(entry.request_id, PLACEHOLDER_SENT)
                elif ledger.note_push_failure(entry.request_id):
                    self._delivery_unrecoverable.add(entry.request_id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[Supervisor] delivery sweep entry failed request_id=%s",
                    entry.request_id, exc_info=True,
                )
                continue

    async def _replay_delivery_entries(self) -> None:
        """台账待重放项发 KIND_SUBSCRIBE_BY_ID（身份型契约，载荷仅身份字段）。

        触发点两处：attach_gateway_connection（接入/重连）与 sweep 的
        _delivery_replay_retry 重试。并发守卫=_delivery_replay_lock：两路径在同一
        事件循环可 await 交错，串行化防止双份 KIND_SUBSCRIBE_BY_ID（query_id 每次
        新生成，worker 侧无法去重）。主路径=路由重绑当前 attach 的 (ws, send_lock)；
        重放帧的 server-push 标记仅在路由缺失时经 _wire_route 回落。
        清理点见 _delivery_note_forward（新增）。
        """
        ledger = self._delivery_ledger
        if ledger is None:
            return
        if self._ipc_mode == FRONT_LOOPBACK:
            return
        async with self._delivery_replay_lock:
            conn = self._conn
            if conn is None:
                # 重放请求不静默吞掉：置延迟标记（sweep 补放路径消费），
                # 可观测（atomgit 9722 id=200378287 同批／9707 id=200332185）。
                self._delivery_replay_requested = True
                logger.info("[Supervisor] delivery replay deferred: no IPC connection")
                return
            self._delivery_replay_requested = False
            await self._replay_delivery_entries_locked(ledger, conn)

    async def _replay_delivery_entries_locked(
        self, ledger: DeliveryLedger, conn: IpcConnection
    ) -> None:
        for entry in ledger.entries():
            if entry.placeholder_state in PLACEHOLDER_TERMINAL_STATES:
                continue
            if entry.request_id in self._delivery_unrecoverable:
                continue
            dispatch_id = entry.dispatch_id
            if dispatch_id and self._gateway_ws is not None:
                existing = self._routes.get(dispatch_id)
                # 网关重连后旧路由仍占位时也必须重绑当前 socket：worker 重放帧
                # 经 _wire_route 优先命中路由表，绑死旧 ws 会把重放静默丢弃
                # （atomgit 9722 id=199785194 / 19:12 判词 :1699）。
                if existing is None or existing[0] is not self._gateway_ws:
                    stamp = (self._gateway_ws, self._gateway_lock)
                    self._routes[dispatch_id] = stamp
                    self._delivery_replay_route_stamps[dispatch_id] = stamp
                    self._delivery_replay_routes.add(dispatch_id)
            try:
                await conn.send({
                    "kind": KIND_SUBSCRIBE_BY_ID,
                    "generation": self._peer_generation,
                    "request_id": entry.request_id,
                    "dispatch_id": dispatch_id,
                    "query_id": uuid.uuid4().hex,
                    "worker_instance": entry.worker_instance,
                    "after": entry.sequence,
                    "payload": {
                        "channel_id": entry.channel_id,
                        "user_id": entry.user_id,
                        "app_id": entry.app_id,
                        "agent_ref": entry.agent_ref_json,
                        "session_id": entry.session_id,
                    },
                })
            except (OSError, RuntimeError):
                self._delivery_replay_retry = True
                logger.info("[Supervisor] subscribe_by_id lost on IPC detach")
                return
            except Exception:  # noqa: BLE001 - 单条构造/发送异常不外溢整个重放轮次（atomgit 199428673）
                logger.warning(
                    "[Supervisor] subscribe_by_id entry failed request_id=%s",
                    entry.request_id, exc_info=True,
                )
                continue

    def _start_side_tasks(self) -> None:
        generation = self._generation
        self._side_tasks.extend(
            [
                asyncio.create_task(self._heartbeat(generation), name="runtime-heartbeat"),
                asyncio.create_task(self._watchdog(generation), name="runtime-watchdog"),
                asyncio.create_task(self._watch_process(generation), name="runtime-process-watch"),
                asyncio.create_task(self._reconcile_owner_survival(), name="runtime-owner-survival"),
            ]
        )
        if self._completion_acks:
            self._start_completion_ack_sender()

    async def _cancel_side_tasks(self, *, timeout: float | None = None) -> None:
        tasks = self._side_tasks
        self._side_tasks = []
        self._completion_ack_task = None
        for task in tasks:
            task.cancel()
        if not tasks:
            return
        gathered = asyncio.gather(*tasks, return_exceptions=True)
        if timeout is None:
            await gathered
            return
        try:
            await asyncio.wait_for(gathered, timeout=max(0.0, timeout))
        except asyncio.TimeoutError:
            logger.warning(
                "[Supervisor] side tasks did not stop within the shutdown budget"
            )

    async def _heartbeat(self, generation: int) -> None:
        connection = self._conn
        if connection is not None and hasattr(connection, "send_heartbeats"):
            try:
                await connection.send_heartbeats(_HEARTBEAT_INTERVAL)
            except (OSError, RuntimeError, IpcError) as exc:
                if generation != self._generation:
                    return
                if not self._stopping and not self._closing and not self._terminating:
                    logger.warning("[Supervisor] IPC heartbeat sender stopped: %s: %s", type(exc).__name__, exc)
            return
        while not self._stopping and generation == self._generation:
            await asyncio.sleep(_HEARTBEAT_INTERVAL)
            conn = self._conn
            if conn is None or generation != self._generation:
                return
            try:
                await conn.send({"kind": KIND_HEARTBEAT})
            except (OSError, RuntimeError):
                return

    async def _watchdog(self, generation: int) -> None:
        last_local_stall = 0.0
        fresh_request_since = 0.0
        while not self._stopping and generation == self._generation:
            expected_wakeup = time.monotonic() + _WATCHDOG_INTERVAL
            await asyncio.sleep(_WATCHDOG_INTERVAL)
            self._event_loop_lag = max(0.0, time.monotonic() - expected_wakeup)
            if generation != self._generation:
                return
            now = time.monotonic()
            conn = self._conn
            if conn is not None and hasattr(conn, "liveness_snapshot"):
                received_at, beat = conn.liveness_snapshot()
                self._last_rx = max(self._last_rx, received_at)
                if beat is not None:
                    self._note_worker_beat(beat[0], received_at=beat[1])
            if self._event_loop_lag >= _WATCHDOG_INTERVAL:
                last_local_stall = now
                # Dispatch may run immediately after resume, ahead of this timer.
                # Require issuance after the missed tick was already a local stall
                # and within one watchdog interval of this wakeup.
                fresh_request_since = max(expected_wakeup + _WATCHDOG_INTERVAL, now - _WATCHDOG_INTERVAL)
                self._observed_loop_lag = max(self._observed_loop_lag, self._event_loop_lag)
            if now - self._last_rx > _HEARTBEAT_TIMEOUT:
                conn = self._conn
                if conn is None:
                    return
                evidence = "no incoming frames"
                if last_local_stall and self._last_rx <= last_local_stall:
                    logger.warning(
                        "[Supervisor] supervisor event loop stalled; probing generation=%s "
                        "peak_lag=%.1fs probe_budget=%.1fs",
                        generation, self._observed_loop_lag, _HEARTBEAT_INTERVAL,
                    )
                    probe = await conn.probe_heartbeat(
                        _HEARTBEAT_INTERVAL, correlated=self._peer_echoes_probe,
                        request_since=max(fresh_request_since, now - _WATCHDOG_INTERVAL),
                        generation=self._peer_generation, write_grace=_WATCHDOG_INTERVAL,
                    )
                    if self._stopping or generation != self._generation or conn is not self._conn:
                        return
                    evidence = probe.state
                    if probe.frame is not None:
                        logger.info("[Supervisor] worker recovery round trip confirmed generation=%s evidence=%s",
                                    generation, evidence)
                        last_local_stall = 0.0
                        # The I/O reader confirmed the peer even if the pump is still busy.
                        if self._last_rx < probe.received_at:
                            self._last_rx = probe.received_at
                        self._note_worker_beat(probe.frame, received_at=probe.received_at)
                        continue
                else:
                    # A normal wakeup may precede delivery of a completed receive.
                    await asyncio.sleep(0)
                    if self._stopping or generation != self._generation or conn is not self._conn:
                        return
                    if time.monotonic() - self._last_rx <= _HEARTBEAT_TIMEOUT:
                        continue
                now = time.monotonic()
                reason = {
                    "write_timeout": "runtime worker IPC probe write timed out",
                    "write_failed": "runtime worker IPC probe write failed",
                    "connection_closed": "runtime worker IPC connection closed",
                }.get(evidence, "runtime worker heartbeat timed out")
                logger.warning(
                    "[Supervisor] %s; last_rx_age=%.1fs forward_queued=%s generation=%s pid=%s evidence=%s",
                    reason, now - self._last_rx,
                    self._forward_queue.qsize() if self._forward_queue is not None else 0,
                    generation,
                    self._worker_pid,
                    evidence,
                )
                self._log_diagnostics(reason)
                self._unhealthy_reason = reason
                await conn.close()
                return
            if await self._classify_startup_wedge(now):
                return
            if self._worker_last_beat and await self._classify_worker_stall(now):
                return
            continue

    async def _classify_worker_stall(self, now: float) -> bool:
        """Separate a stalled business loop from a healthy transport.

        Returns True when the session was terminated and the Worker is being
        replaced, so the caller stops checking this generation.
        """
        beat_age = now - self._worker_last_beat
        if beat_age <= _WORKER_STALL_WARN:
            self._stall_warned_at = 0.0
            return False
        if beat_age > _WORKER_STALL_RESTART:
            logger.warning(
                "[Supervisor] runtime worker business loop stalled %.1fs "
                "(transport alive); restarting generation=%s pid=%s business=%s",
                beat_age,
                self._generation,
                self._worker_pid,
                json.dumps(self._worker_stall_context or {"operation": "unknown"}, ensure_ascii=True),
            )
            if self._claim_terminal("worker.unresponsive"):
                attrs = self._worker_attrs(launch=self._current_launch)
                attrs["runtime.stall_seconds"] = round(beat_age, 1)
                self._trace_span(
                    "worker.unresponsive",
                    level="terminal",
                    attributes=attrs,
                    outcome="error",
                    reason_code="loop_stall",
                )
            self._log_diagnostics("worker business loop stalled")
            self._unhealthy_reason = "worker business loop stalled"
            conn = self._conn
            if conn is not None:
                await conn.close()
            return True
        if now - self._stall_warned_at >= _WATCHDOG_INTERVAL * 2:
            self._stall_warned_at = now
            logger.warning(
                "[Supervisor] runtime worker loop unresponsive %.1fs "
                "(transport alive, waiting up to %.0fs); pid=%s business=%s",
                beat_age,
                _WORKER_STALL_RESTART,
                self._worker_pid,
                json.dumps(self._worker_stall_context or {"operation": "unknown"}, ensure_ascii=True),
            )
            self._log_diagnostics("worker loop unresponsive")
        return False

    async def _classify_startup_wedge(self, now: float) -> bool:
        """Replace a Worker whose Runtime load never reaches readiness.

        A wedged load keeps the transport and business loop healthy: heartbeats
        flow and refusals answer instantly, so neither the stall watchdog nor a
        FAILED frame can observe it. Only AGENT_READY staying absent past the
        cold-start budget reveals it. Returns True when the session was
        terminated and the Worker is being replaced, so the caller stops
        checking this generation.
        """
        started = self._startup_ready_started
        if started is None or self._worker_reached_ready or self._fatal:
            return False
        age = now - started
        if age < _WORKER_STARTUP_READY_WARN:
            return False
        if age < _WORKER_STARTUP_READY_RESTART:
            if now - self._startup_warned_at >= _WATCHDOG_INTERVAL * 2:
                self._startup_warned_at = now
                logger.warning(
                    "[Supervisor] runtime worker startup not ready %.0fs after bring-up "
                    "(still warming, replacing at %.0fs); pid=%s",
                    age, _WORKER_STARTUP_READY_RESTART, self._worker_pid,
                )
                self._log_diagnostics("worker startup slow")
            return False
        logger.warning(
            "[Supervisor] runtime worker startup not ready after %.0fs; replacing "
            "generation=%s pid=%s",
            age, self._generation, self._worker_pid,
        )
        if self._claim_terminal("worker.unresponsive"):
            attrs = self._worker_attrs(launch=self._current_launch)
            attrs["runtime.startup_seconds"] = round(age, 1)
            self._trace_span(
                "worker.unresponsive",
                level="terminal",
                attributes=attrs,
                outcome="error",
                reason_code="startup_not_ready",
            )
        self._log_diagnostics("worker startup not ready")
        self._unhealthy_reason = "runtime worker startup not ready"
        conn = self._conn
        if conn is not None:
            await conn.close()
        return True

    async def _watch_early_exit(self, process: WorkerProcess) -> None:
        """Report an exit that happens between spawn and HELLO.

        The regular watcher starts only after HELLO validation; without this
        window a Worker that dies during startup would produce no terminal
        event. Both watchers share ``_terminal_events`` so the exit is counted
        once.
        """
        pid = process.pid
        launch = process.launch
        while not self._stopping:
            if self._process is not process:
                return
            code = await process.wait(timeout=1.0)
            if code is None:
                continue
            if self._stopping or self._process is not process:
                return
            self._trace_worker_exit(pid, launch, code)
            return

    async def _watch_process(self, generation: int) -> None:
        process = self._process if self._owns_process else None
        if process is None:
            return
        while not self._stopping and generation == self._generation:
            code = await process.wait(timeout=1.0)
            if code is None:
                continue
            if self._stopping or generation != self._generation:
                return
            logger.warning(
                "[Supervisor] runtime worker exited: code=%s stderr=%s worker_instance=%s",
                code,
                process.stderr_path,
                self._worker_instance,
            )
            self._trace_worker_exit(
                getattr(process, "pid", None),
                getattr(process, "launch", None),
                code,
                instance=self._worker_instance,
            )
            await self._reconcile_exited_worker(self._worker_instance)
            conn = self._conn
            if conn is not None:
                await conn.close()
            return

    async def _reconcile_exited_worker(self, instance: str | None) -> None:
        """Publish committed interruption only after process exit is confirmed."""
        if not instance:
            return
        from jiuwenswarm.server.execution_state import SessionExecutionStateStore

        try:
            recovered = await asyncio.to_thread(
                SessionExecutionStateStore().reconcile_exited_owner, instance,
            )
        except Exception:  # noqa: BLE001
            logger.exception("[Supervisor] execution recovery failed worker_instance=%s", instance)
            return
        logger.warning(
            "[Supervisor] exited_owner_reconcile worker_instance=%s recovered=%d sessions=%s",
            instance, len(recovered),
            [(item.projection.session_id, item.projection.revision) for item in recovered],
        )
        await self._publish_recovered(recovered, instance)

    async def _reconcile_owner_survival(self) -> None:
        """Recover facts a Front restart could not observe being abandoned.

        Runs once per bring-up: dead previous owners are proven via their
        recorded process identity and interrupted; unclaimed admissions of a
        previous Front process settle; alive or unobservable owners stay
        unresolved so metadata keeps reporting ``recovery_pending``.
        """
        from jiuwenswarm.server.execution_state import SessionExecutionStateStore

        live = {self._worker_instance} - {None}
        try:
            recovered = await asyncio.to_thread(
                SessionExecutionStateStore().reconcile_front_restart, live,
            )
        except Exception:  # noqa: BLE001
            logger.exception("[Supervisor] owner survival scan failed")
            return
        await self._publish_recovered(recovered, "front-restart")

    async def _publish_recovered(self, recovered: list, instance: str) -> None:
        from jiuwenswarm.server.gateway_push.wire import build_server_push_wire

        for item in recovered:
            projection = item.projection
            logger.warning(
                "[Supervisor] execution_interrupted worker_instance=%s session_id=%s revision=%s "
                "is_processing=%s channels=%s tenant_key=%s",
                instance, projection.session_id, projection.revision,
                projection.is_processing, item.channel_ids, item.tenant_key,
            )
            if item.tenant_key is not None:
                # The current Gateway server-push fallback addresses a bare
                # session_id. Keep enterprise recovery scoped to durable
                # metadata queries until it accepts tenant-scoped routing.
                continue
            if self._forwarder is None or self._gateway_ws is None or self._gateway_lock is None:
                continue
            for channel_id in item.channel_ids:
                state_payload = {
                    "event_type": "runtime.snapshot" if projection.is_processing else "chat.processing_status",
                    "is_processing": projection.is_processing,
                    "revision": projection.revision,
                    "runtime_state_revision": projection.revision,
                    "execution_state": projection.state,
                    "execution_reason": projection.reason,
                    "history_required": True,
                }
                if not projection.is_processing:
                    state_payload["is_complete"] = True
                wire = build_server_push_wire({
                    "request_id": projection.execution_id,
                    "channel_id": channel_id,
                    "session_id": projection.session_id,
                    "payload": state_payload,
                    "metadata": {"runtime_state_revision": projection.revision},
                })
                try:
                    await self._forwarder.send(wire, ws=self._gateway_ws, send_lock=self._gateway_lock)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "[Supervisor] execution recovery push failed session_id=%s revision=%s",
                        projection.session_id, projection.revision,
                    )

    async def _shutdown_owned_worker(self, *, deadline: float) -> None:
        incomplete = []
        conn = self._conn
        process = self._process
        if conn is not None and conn is not self._validated_conn:
            if process is None or getattr(process, "pid", None) is None:
                raise RuntimeError("Worker deployment validation incomplete; termination refused")
            # A Popen handle establishes ownership of our own child even before
            # HELLO, but does not authorize IPC commands on an unverified peer.
            conn = None
        # IPC and graceful exit must leave time for forced exit observation.
        grace = deadline - min(1.0, max(0.0, deadline - time.monotonic()) / 2)
        if conn is not None:
            self._shutdown_done = asyncio.get_running_loop().create_future()
            try:
                await asyncio.wait_for(
                    conn.send({"kind": KIND_SHUTDOWN}), timeout=max(0.0, grace - time.monotonic())
                )
                if self._loop_task is not None:
                    outcome = await asyncio.wait_for(
                        asyncio.shield(self._shutdown_done), timeout=max(0.0, grace - time.monotonic())
                    )
                    if not outcome.get("ok"):
                        incomplete.append(str(outcome.get("error") or "Worker reported incomplete shutdown"))
                        logger.error("[Supervisor] Worker shutdown incomplete: %s", outcome.get("error"))
            except (OSError, RuntimeError, asyncio.TimeoutError):
                incomplete.append("Worker shutdown acknowledgement missing")
                logger.warning("[Supervisor] Worker shutdown acknowledgement missing or shutdown deadline exhausted")
        if process is not None:
            if conn is None:
                # No validated peer received a shutdown request. Stop only the
                # Popen-owned child now instead of waiting for an impossible ACK.
                await process.stop(timeout=max(0.0, deadline - time.monotonic()))
            elif await process.wait(timeout=max(0.0, grace - time.monotonic())) is None:
                incomplete.append("Worker forced to exit after graceful shutdown deadline")
                await process.stop(timeout=max(0.0, deadline - time.monotonic()))
        if self._worker_pid is not None and self._worker_create_time is not None:
            forced = await asyncio.to_thread(self._reap_validated_worker, deadline=deadline)
            if forced:
                incomplete.append("Validated Worker required forced exit")
        self._process = None
        self._clear_attached_worker_identity()
        self._validated_conn = None
        if incomplete:
            raise WorkerShutdownIncomplete("; ".join(incomplete))

    def _clear_attached_worker_identity(self) -> None:
        if self._ipc_mode == FRONT_LOOPBACK:
            self._worker_pid = None
            self._worker_create_time = None
            self._worker_instance = None

    def _ignore_reused_attached_pid(self) -> bool:
        if self._ipc_mode != FRONT_LOOPBACK:
            return False
        logger.warning(
            "[Supervisor] attached Worker PID was reused; skipping retired identity pid=%s", self._worker_pid,
        )
        self._clear_attached_worker_identity()
        self._owns_process = False
        return True

    def _reap_validated_worker(self, *, deadline: float, terminate: bool = False) -> bool:
        """Observe final exit and return whether a validated process needed force."""
        forced = False
        import psutil
        worker_pid, worker_create_time = self._worker_pid, self._worker_create_time
        if worker_pid is None or worker_create_time is None:
            return False
        try:
            process = psutil.Process(worker_pid)
            if not process_identity_matches(worker_pid, worker_create_time, process=process):
                if self._ignore_reused_attached_pid():
                    return False
                raise RuntimeError("Worker PID identity changed during final exit")
            if terminate:
                process.terminate()
            # A blocked POSIX loop cannot handle SIGTERM yet. Reserve part of
            # this deadline to observe forced exit before replacing the Worker.
            grace = deadline - min(1.0, max(0.0, deadline - time.monotonic()) / 2)
            try:
                process.wait(timeout=max(0.0, grace - time.monotonic()))
            except psutil.TimeoutExpired as exc:
                if not process_identity_matches(worker_pid, worker_create_time, process=process):
                    if self._ignore_reused_attached_pid():
                        return False
                    raise RuntimeError("Worker PID identity changed during final exit") from exc
                logger.error("[Supervisor] Worker final exit timed out; forcing validated process termination")
                process.kill()
                forced = True
                try:
                    process.wait(timeout=max(0.0, deadline - time.monotonic()))
                except psutil.TimeoutExpired as exit_error:
                    raise WorkerExitUnconfirmed(
                        "Validated Worker exit could not be observed before the shutdown deadline"
                    ) from exit_error
        except psutil.NoSuchProcess:
            pass
        self._owns_process = False
        return forced

    async def _stop_spawned_process(self) -> None:
        process = self._process
        self._process = None
        self._current_launch = None
        self._spawn_started_mono = None
        self._worker_pid = None
        self._worker_instance = None
        self._peer_generation = None
        if process is None:
            return
        await process.stop()
        self._owns_process = False
