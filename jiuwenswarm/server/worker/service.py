# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Runtime Worker service loop.

The process binds IPC first, then loads Agent Runtime. Supervisor disconnects
do not unload OpenJiuwen in resident mode. A Front-attached source instead
connects before loading Runtime and shuts down on its first session's EOF.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import os
import time
from typing import Any

from jiuwenswarm.server.ipc.protocol import IpcError, KIND_HELLO, KIND_SHUTDOWN_DONE, PROTOCOL_VERSION
from jiuwenswarm.server.ipc.server import IpcServer
from jiuwenswarm.server.ipc.session import IpcSessionSource
from jiuwenswarm.server.ipc.stream import IpcConnection
from jiuwenswarm.server.ipc.flow_control import FLOW_CAPABILITY
from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
from jiuwenswarm.server.worker.diagnostics import LoopBeat, heartbeat_reply
from jiuwenswarm.server.worker.gateway_bridge import ConnHolder, WorkerGatewayBridge
from jiuwenswarm.server.worker.signals import RuntimeSignalSink

logger = logging.getLogger(__name__)

_RUNTIME_LOAD_SHUTDOWN_TIMEOUT = 10.0
_DISPATCH_SHUTDOWN_TIMEOUT = 10.0
_RUNTIME_SHUTDOWN_TIMEOUT = 30.0
SHUTDOWN_TIMEOUT = 30.0


class WorkerForceExit(RuntimeError):
    """Dispatch ignored cancellation, so Runtime shutdown must not run."""


def _trace_enabled(trace_state: dict[str, Any] | None) -> bool:
    settings = (trace_state or {}).get("settings")
    return bool(settings is not None and getattr(settings, "enabled", False))


def _trace_recorder(trace_state: dict[str, Any] | None) -> Any:
    """Return the recorder without importing lifecycle while disabled."""
    if not _trace_enabled(trace_state):
        return None
    try:
        from jiuwenswarm.runtime_trace.lifecycle import current_recorder

        return current_recorder()
    except Exception:  # noqa: BLE001 - tracing must not affect worker flow
        return None


def _trace_lifecycle(trace_state: dict[str, Any] | None) -> Any:
    if not _trace_enabled(trace_state):
        return None
    try:
        from jiuwenswarm.runtime_trace import lifecycle

        return lifecycle
    except Exception:  # noqa: BLE001
        logger.warning("[Worker] runtime trace lifecycle unavailable", exc_info=True)
        return None


async def serve_worker(socket_path: str, *, host: str, port: int,
                       code_identity_value: str | None = None,
                       session_source: IpcSessionSource | None = None,
                       before_admission: Callable[[], Callable[[], None] | None] | None = None,
                       trace_state: dict[str, Any] | None = None) -> None:
    from jiuwenswarm.server.runtime.mcp.stdio_ownership import install_stdio_ownership_tracking

    install_stdio_ownership_tracking()
    holder = ConnHolder()
    bridge = WorkerGatewayBridge(holder)
    beat = LoopBeat()
    dispatcher = WorkerDispatcher(bridge, beat=beat)
    loaded: dict[str, Any] = {"runtime": None}
    start_notified = False

    async def mark_ready() -> None:
        nonlocal start_notified
        if before_admission is not None:
            dispatcher.idle_maintenance = before_admission()
        await dispatcher.mark_ready()
        if start_notified or dispatcher.shutdown_requested:
            return

        from jiuwenswarm.server.worker.runtime_host import WorkerRuntime

        runtime = loaded["runtime"]
        if isinstance(runtime, WorkerRuntime) and not runtime.stop_event.is_set():
            from jiuwenswarm.extensions_v2.assembly import notify_server_start

            start_notified = True
            runtime.spawn(notify_server_start(), name="server-start")

    signals = RuntimeSignalSink(holder, on_ready=mark_ready)
    server = session_source
    resident_server = None
    if server is None:
        resident_server = IpcServer(socket_path)
        server = resident_server
    await server.start()
    beat.enable_tracking()
    signals.ipc_ready()
    logger.info("[Worker] ipc ready: %s", socket_path if session_source is None else "front_loopback")
    if trace_state is not None:
        clock = trace_state.get("clock")
        if clock is not None:
            clock.mark("ipc_listening")
    runtime_task: asyncio.Task | None = None
    beat_task = asyncio.create_task(_beat_loop(beat), name="worker-loop-beat")
    instance = bridge.events.instance
    from jiuwenswarm.common.native_picker.policy import native_picker_allowed

    worker_native_picker_allowed = native_picker_allowed()
    if trace_state is not None:
        trace_state["instance"] = instance
    recorder = _trace_recorder(trace_state)
    if recorder is not None:
        recorder.set_worker_instance(instance)
    conn: IpcConnection | None = None
    shutdown_conn: IpcConnection | None = None
    # WorkerForceExit means the process must die hard (main logs + os._exit).
    # Capture it so finally does not run graceful `_close_worker` and replace it
    # with CancelledError from ipc server teardown.
    fatal: WorkerForceExit | None = None
    cancelled = False
    try:
        # This is the identity of this process's loaded code, not the source
        # currently on disk at the next Front reconnect. A new Front must
        # reject this Worker after a source/dependency upgrade.
        from jiuwenswarm.server.supervisor.identity import code_identity

        worker_code_identity = (
            code_identity_value if code_identity_value is not None else await asyncio.to_thread(code_identity)
        )
        while True:
            conn = await server.accept()
            _install_heartbeat_fast_path(conn, beat)
            generation = holder.begin_session(
                generation=session_source.generation if session_source is not None else None,
            )
            if trace_state is not None:
                trace_state["generation"] = generation
            recorder = _trace_recorder(trace_state)
            if recorder is not None:
                recorder.set_worker_generation(generation)
            try:
                hello = await _send_hello(
                    conn,
                    runtime_loaded=loaded["runtime"] is not None,
                    generation=generation,
                    instance=instance,
                    code_identity_value=worker_code_identity,
                    native_picker_allowed_value=worker_native_picker_allowed,
                )
                from jiuwenswarm.server.ipc.startup import await_startup_acceptance

                await await_startup_acceptance(conn, hello)
                if os.name == "nt" and resident_server is not None:
                    resident_server.confirm_connection()
                holder.activate_session(conn, generation)
            except (OSError, RuntimeError, asyncio.IncompleteReadError) as exc:
                if os.name == "nt" and resident_server is not None:
                    resident_server.confirm_connection()
                from jiuwenswarm.server.worker.diagnostics import write_worker_failure

                write_worker_failure(exc, stage="HELLO")
                logger.exception("[Worker] HELLO handshake failed pid=%s", os.getpid())
                await _retire_session(holder, dispatcher)
                await conn.close()
                if session_source is not None and not session_source.reconnectable:
                    break
                continue
            if runtime_task is None:
                with beat.activity({"operation": "runtime_load"}):
                    runtime_task = asyncio.create_task(
                        _load_runtime(host, port, signals, dispatcher, loaded, trace_state),
                        name="runtime-load",
                    )
            if holder.last_readiness is not None:
                await conn.send(holder.last_readiness)
            try:
                keep_running = await _read_session(conn, dispatcher)
            except WorkerForceExit as exc:
                fatal = exc
                break
            except (OSError, asyncio.IncompleteReadError, IpcError) as exc:
                attached = session_source is not None and not session_source.reconnectable
                logger.info("[Worker] supervisor disconnected; runtime %s: %r",
                            "shutting down" if attached else "stays resident", exc)
                await _retire_session(holder, dispatcher)
                await conn.close()
                if attached:
                    break
                continue
            await _retire_session(holder, dispatcher)
            if not keep_running or dispatcher.shutdown_requested:
                shutdown_conn = conn
                break
            await conn.close()
            if session_source is not None and not session_source.reconnectable:
                break
    except asyncio.CancelledError:
        cancelled = True
        logger.info("[Worker] stop requested")
    finally:
        # The business shutdown budget starts here; tracing shares it and is
        # capped at the short drain limit.
        shutdown_started = time.monotonic()
        business_deadline = shutdown_started + 20.0
        lifecycle = None
        try:
            beat_task.cancel()
            await asyncio.gather(beat_task, return_exceptions=True)
            lifecycle = _trace_lifecycle(trace_state)
            if lifecycle is not None:
                # A startup root still open means startup never completed; close it
                # before opening the shutdown root (the two never overlap).
                lifecycle.close_open_startup_root()
                lifecycle.start_shutdown_root()
            try:
                if fatal is None:
                    await _close_worker(
                        dispatcher,
                        runtime_task,
                        loaded,
                        server,
                        trace_state=trace_state,
                    )
            except Exception as exc:
                if shutdown_conn is not None:
                    try:
                        await shutdown_conn.send({"kind": KIND_SHUTDOWN_DONE, "ok": False,
                                                  "error": str(exc)})
                    except (OSError, RuntimeError):
                        pass
                if isinstance(exc, WorkerForceExit):
                    fatal = exc
                else:
                    raise
            if shutdown_conn is not None and fatal is None:
                await shutdown_conn.send({"kind": KIND_SHUTDOWN_DONE, "ok": True})
        finally:
            # Drain, load or cancellation can bypass runtime.shutdown. A graceful
            # shutdown already released the owner, so no child is stopped twice.
            try:
                from jiuwenswarm.server.runtime.memory_local_service import local_memory_service

                stop_task = asyncio.create_task(asyncio.to_thread(local_memory_service.force_stop))
                # A late stop signal must not replace WorkerForceExit or skip IPC and trace teardown.
                while not stop_task.cancelled():
                    try:
                        await asyncio.shield(stop_task)
                        break
                    except asyncio.CancelledError:
                        cancelled = True
            except Exception:
                logger.exception("[Worker] failed to stop owned LocalServer before exit")
            beat.close_tracking()
            if conn is not None:
                await conn.close()
            await server.close()
            if lifecycle is not None:
                if fatal is not None:
                    outcome, reason = "cancelled", "dispatch_stuck"
                elif cancelled:
                    outcome, reason = "cancelled", "cancel_requested"
                else:
                    outcome, reason = "success", None
                # Blocking teardown: an await here can be cancelled before the
                # writer drains, losing the shutdown root on Ctrl+C. The call
                # itself is bounded by the shared shutdown deadline.
                lifecycle.shutdown_runtime_trace(
                    deadline_mono=(
                        time.monotonic() + 0.5
                        if fatal is not None
                        else business_deadline
                    ),
                    outcome=outcome,
                    reason_code=reason,
                )
    if fatal is not None:
        raise fatal


async def _beat_loop(beat: LoopBeat) -> None:
    while True:
        beat.beat()
        await asyncio.sleep(1.0)


def _install_heartbeat_fast_path(conn: IpcConnection, beat: LoopBeat) -> None:
    """Answer pings on the reader thread where the transport supports it.

    The pong reports the business loop's stall age, so heartbeats keep
    flowing during a blocked loop without masking the stall itself.
    """
    set_responder = getattr(conn, "set_heartbeat_responder", None)
    if not callable(set_responder) or not hasattr(conn, "send_direct"):
        return

    def respond(message: dict[str, Any]) -> None:
        age = beat.age
        # Sample before the 30s warning: its watchdog tick can precede the
        # concurrent pong, so the preceding 10/20s pongs must carry attribution.
        context = beat.stall_context() if age >= 5.0 else None
        conn.send_direct(heartbeat_reply(age, stall_context=context, probe_id=message.get("probe_id")))

    set_responder(respond)


def _log_late_runtime_load(task: asyncio.Task) -> None:
    """Consume a load that finished after shutdown already moved on."""
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.warning("[Worker] runtime load finished after shutdown timeout: %s", exc)
        return
    logger.warning(
        "[Worker] runtime load finished after shutdown timeout; cleanup already continued"
    )


async def _runtime_for_shutdown(
    runtime_task: asyncio.Task | None,
    loaded: dict[str, Any],
    *,
    timeout: float = _RUNTIME_LOAD_SHUTDOWN_TIMEOUT,
) -> Any:
    """Return a loaded Runtime, or give up once ``timeout`` elapses.

    ``asyncio.wait_for`` still waits until a cancelled task finishes. A load
    blocked in ``asyncio.to_thread`` does not finish when cancelled, so this
    uses ``asyncio.wait`` and continues cleanup while that thread runs.
    """
    runtime = loaded.get("runtime")
    if runtime_task is None:
        return runtime
    done, _pending = await asyncio.wait({runtime_task}, timeout=timeout)
    runtime = loaded.get("runtime")
    if runtime_task not in done:
        logger.warning(
            "[Worker] runtime load still running after %.0fs during shutdown; continuing cleanup",
            timeout,
        )
        runtime_task.cancel()
        runtime_task.add_done_callback(_log_late_runtime_load)
        raise WorkerForceExit("runtime load did not drain before shutdown deadline")
    try:
        return runtime_task.result() or runtime
    except asyncio.CancelledError:
        logger.info("[Worker] runtime load cancelled during shutdown")
        return None
    except Exception:  # noqa: BLE001
        logger.exception("[Worker] runtime load failed during shutdown")
        return runtime


async def _retire_session(holder: ConnHolder, dispatcher: WorkerDispatcher) -> None:
    """Drop one supervisor session and clean up its Gateway attachment."""
    await dispatcher.detach_gateway(remote="supervisor disconnected")
    generation = holder.close_session()
    if generation:
        await dispatcher.retire_generation(generation)


async def _close_worker(
    dispatcher: WorkerDispatcher,
    runtime_task: asyncio.Task | None,
    loaded: dict[str, Any],
    server: Any,
    *,
    trace_state: dict[str, Any] | None = None,
    dispatch_timeout: float = _DISPATCH_SHUTDOWN_TIMEOUT,
    load_timeout: float | None = None,
    runtime_timeout: float = _RUNTIME_SHUTDOWN_TIMEOUT,
    total_timeout: float = SHUTDOWN_TIMEOUT,
) -> None:
    """Cancel active dispatch before shutting the Runtime down.

    A dispatch that is still running after the drain timeout keeps its
    reference to Runtime. Skip the graceful shutdown and force the process
    to exit instead of releasing that Runtime underneath it.
    """
    deadline = time.monotonic() + total_timeout

    def remaining(stage_limit: float) -> float:
        return max(0.001, min(stage_limit, deadline - time.monotonic()))

    recorder = _trace_recorder(trace_state)
    dispatch_handle = (
        recorder.start(
            "shutdown.step.dispatch_drain",
            parent=recorder.shutdown_handle,
            level="normal",
        )
        if recorder is not None
        else None
    )
    drained = await dispatcher.drain(timeout=remaining(dispatch_timeout))
    if recorder is not None:
        recorder.end(
            dispatch_handle,
            "success" if drained else "error",
            attributes=None
            if drained
            else {"runtime.reason_code": "dispatch_stuck"},
        )
    if not drained:
        logger.error(
            "[Worker] dispatch still running after shutdown timeout; skipping runtime shutdown"
        )
        _reap_owned_subprocesses()
        raise WorkerForceExit("dispatch still running")
    # Dispatch has finished. Stop only subprocesses this Worker registered
    # (stdio MCP, mailbox and CLI logins) so their wait() calls can return.
    # Do this on the event-loop thread: a saturated default executor must not
    # postpone shutdown. Application-market and sandbox processes keep their
    # own stop paths.
    _reap_owned_subprocesses()
    # An interrupted cold import can need more than the old per-stage cap.
    # Let it finish within the same total deadline before closing its Runtime.
    load_limit = total_timeout if load_timeout is None else load_timeout
    runtime_handle = (
        recorder.start(
            "shutdown.step.runtime",
            parent=recorder.shutdown_handle,
            level="normal",
        )
        if recorder is not None
        else None
    )
    runtime = await _runtime_for_shutdown(runtime_task, loaded, timeout=remaining(load_limit))
    runtime_ok = True
    try:
        if runtime is not None:
            await _shutdown_runtime(runtime, timeout=remaining(runtime_timeout))
    except WorkerForceExit:
        runtime_ok = False
        raise
    finally:
        if recorder is not None:
            recorder.end(
                runtime_handle,
                "success" if runtime_ok else "error",
                attributes=None
                if runtime_ok
                else {"runtime.reason_code": "shutdown_timeout"},
            )
    # Python 3.12+ Server.wait_closed waits for accepted transports too.
    # Keep the session open for shutdown.done, then fully close in serve_worker.
    ipc_handle = (
        recorder.start(
            "shutdown.step.ipc",
            parent=recorder.shutdown_handle,
            level="normal",
        )
        if recorder is not None
        else None
    )
    close = getattr(server, "stop_accepting", None) or getattr(server, "close", None)
    if callable(close):
        await close()
    if recorder is not None:
        recorder.end(ipc_handle, "success")


async def _shutdown_runtime(runtime: Any, *, timeout: float) -> None:
    task = asyncio.create_task(_invoke_shutdown(runtime))
    done, _pending = await asyncio.wait({task}, timeout=timeout)
    if task not in done:
        logger.warning(
            "[Worker] runtime shutdown still running after %.0fs; continuing cleanup",
            timeout,
        )
        task.cancel()
        task.add_done_callback(_log_late_runtime_load)
        raise WorkerForceExit("runtime shutdown exceeded shared deadline")
    try:
        task.result()
    except asyncio.CancelledError:
        logger.info("[Worker] runtime shutdown cancelled")
    except Exception:  # noqa: BLE001
        logger.exception("[Worker] runtime shutdown failed")
        raise WorkerForceExit("runtime shutdown failed; persistence or resource cleanup incomplete") from None


def _reap_owned_subprocesses() -> None:
    from jiuwenswarm.common.owned_subprocess import stop_owned_subprocesses

    stop_owned_subprocesses()


async def _invoke_shutdown(runtime: Any) -> None:
    shutdown = getattr(runtime, "shutdown", None)
    if callable(shutdown):
        await shutdown()
    else:
        stop = getattr(runtime, "stop", None)
        if callable(stop):
            await stop()


async def _load_runtime(
    host: str,
    port: int,
    signals: RuntimeSignalSink,
    dispatcher: WorkerDispatcher,
    loaded: dict[str, Any],
    trace_state: dict[str, Any] | None = None,
) -> Any:
    from jiuwenswarm.server.worker.lifecycle import WorkerRuntime, start_worker_runtime

    async def constructed(server: Any) -> WorkerRuntime:
        # Retain a cleanup owner even when preparation fails after construction.
        # Shutdown still waits for the loader to stop before releasing resources.
        loaded["runtime"] = WorkerRuntime(server=server, stop_event=asyncio.Event())
        await dispatcher.bind_runtime(server)
        return loaded["runtime"]

    try:
        runtime = await start_worker_runtime(
            host,
            port,
            signals,
            on_constructed=constructed,
            trace_state=trace_state,
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("[Worker] runtime load failed: %s", exc)
        signals.failed(str(exc))
        await dispatcher.mark_failed(str(exc))
        if _trace_enabled(trace_state):
            try:
                from jiuwenswarm.runtime_trace.lifecycle import (
                    attach_runtime_trace_on_failure,
                )

                await asyncio.to_thread(
                    attach_runtime_trace_on_failure,
                    settings=(trace_state or {}).get("settings"),
                    clock=(trace_state or {}).get("clock"),
                    worker_instance=(trace_state or {}).get("instance"),
                    generation=(trace_state or {}).get("generation"),
                    reason_code="runtime_load_failed",
                )
            except Exception:  # noqa: BLE001 - trace must not mask load failure
                logger.warning(
                    "[Worker] runtime trace failure attach skipped", exc_info=True
                )
        raise
    loaded["runtime"] = runtime
    return runtime


async def _send_hello(
    conn: IpcConnection,
    *,
    runtime_loaded: bool,
    generation: int,
    instance: str,
    code_identity_value: str | None = None,
    native_picker_allowed_value: bool | None = None,
) -> dict[str, Any]:
    from jiuwenswarm.server.supervisor.identity import code_identity, data_scope, deployment_scope
    from jiuwenswarm.common.process_identity import process_identity_fields
    import psutil
    from jiuwenswarm.common.native_picker.policy import native_picker_allowed

    if native_picker_allowed_value is None:
        native_picker_allowed_value = native_picker_allowed()
    try:
        process_fields = process_identity_fields(os.getpid())
    except (psutil.Error, OSError) as exc:
        logger.exception("[Worker] HELLO pid=%s process identity failed: %s", os.getpid(), exc)
        raise RuntimeError(f"Worker HELLO pid={os.getpid()} process identity failed: {exc}") from exc
    identity = code_identity_value if code_identity_value is not None else await asyncio.to_thread(code_identity)
    hello = {
            "kind": KIND_HELLO,
            "protocol": PROTOCOL_VERSION,
            "pid": os.getpid(),
            "instance": instance,
            "stub": False,
            "native_picker_allowed": bool(native_picker_allowed_value),
            "runtime_loaded": runtime_loaded,
            "generation": generation,
            "data_scope": data_scope(),
            "deployment_scope": deployment_scope(),
            "shutdown_ack": True,
            "heartbeat_probe": True,
            "ipc_flow_control": FLOW_CAPABILITY,
            **process_fields,
            "code_identity": identity,
        }
    await conn.send(hello)
    return hello


async def _read_session(conn: IpcConnection, dispatcher: WorkerDispatcher) -> bool:
    async def receive() -> bool:
        while True:
            message = await conn.recv()
            if not await dispatcher.handle(message, conn):
                return False

    replies = dispatcher.completion_replies(conn)
    receiver = asyncio.create_task(receive(), name="runtime-ipc-dispatch")
    clean_shutdown = False
    try:
        done, _ = await asyncio.wait({receiver, replies.failure}, return_when=asyncio.FIRST_COMPLETED)
        if receiver in done:
            result = receiver.result()
            clean_shutdown = result is False
            return result
        raise replies.failure.result()
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        await dispatcher.retire_completion_replies(replies.generation, flush=clean_shutdown)
