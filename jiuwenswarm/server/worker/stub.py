# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""In-process protocol stub used by tests and local IPC checks.

The stub speaks the Worker IPC protocol and never imports OpenJiuwen.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid

from jiuwenswarm.server.ipc.protocol import (
    KIND_GATEWAY_ATTACH,
    KIND_HELLO,
    KIND_HEARTBEAT,
    KIND_READINESS,
    KIND_REQUEST,
    KIND_REQUEST_DONE,
    KIND_SHUTDOWN,
    KIND_SHUTDOWN_DONE,
    KIND_WIRE,
    PROTOCOL_VERSION,
)
from jiuwenswarm.server.ipc.flow_control import FLOW_CAPABILITY
from jiuwenswarm.server.ipc.server import IpcServer
from jiuwenswarm.server.ipc.session import IpcSessionSource
from jiuwenswarm.server.worker.diagnostics import (
    arm_stall_dump,
    cancel_stall_dump,
    heartbeat_reply,
    write_worker_failure,
)

logger = logging.getLogger(__name__)


class StubExit(Exception):
    """Ask the Worker entrypoint to terminate this stub process."""


async def serve_stub(
    socket_path: str,
    *,
    ready_delay: float = 0.0,
    exit_on_request: bool = False,
    code_identity_value: str | None = None,
    session_source: IpcSessionSource | None = None,
) -> None:
    server = session_source if session_source is not None else IpcServer(socket_path)
    await server.start()
    logger.info("[Worker] stub ipc ready: %s", socket_path if session_source is None else "front_loopback")
    generation = 0
    runtime_loaded = False
    instance = uuid.uuid4().hex
    try:
        # Match the resident service: identity belongs to this process, even
        # when a Front reconnects after the source checkout has changed.
        from jiuwenswarm.server.supervisor.identity import code_identity

        worker_code_identity = (
            code_identity_value if code_identity_value is not None else await asyncio.to_thread(code_identity)
        )
        while True:
            conn = await server.accept()
            generation = (session_source.generation if session_source is not None
                          and session_source.generation is not None else generation + 1)
            try:
                closed = await _serve_one(
                    conn,
                    generation=generation,
                    ready_delay=ready_delay,
                    exit_on_request=exit_on_request,
                    runtime_loaded=runtime_loaded,
                    instance=instance,
                    code_identity_value=worker_code_identity,
                )
            except (OSError, RuntimeError, asyncio.IncompleteReadError):
                runtime_loaded = True
                if session_source is not None and not session_source.reconnectable:
                    return
                continue
            finally:
                cancel_stall_dump()
                await conn.close()
            runtime_loaded = True
            if closed:
                return
    finally:
        await server.close()


async def _serve_one(
    conn: object,
    *,
    generation: int,
    ready_delay: float,
    exit_on_request: bool,
    runtime_loaded: bool,
    instance: str,
    code_identity_value: str | None = None,
) -> bool:
    from jiuwenswarm.server.supervisor.identity import code_identity, data_scope, deployment_scope
    from jiuwenswarm.common.process_identity import process_identity_fields
    import psutil

    try:
        process_fields = process_identity_fields(os.getpid())
    except (psutil.Error, OSError) as exc:
        write_worker_failure(exc, stage="HELLO")
        logger.exception("[Worker] stub HELLO pid=%s process identity failed: %s", os.getpid(), exc)
        raise RuntimeError(f"Worker stub HELLO pid={os.getpid()} process identity failed: {exc}") from exc

    send = getattr(conn, "send")
    recv = getattr(conn, "recv")
    set_responder = getattr(conn, "set_heartbeat_responder", None)
    if set_responder is not None:
        set_responder(lambda frame: conn.send_direct(heartbeat_reply(None, probe_id=frame.get("probe_id"))))
    hello = {
            "kind": KIND_HELLO,
            "protocol": PROTOCOL_VERSION,
            "pid": os.getpid(),
            "instance": instance,
            "stub": True,
            "runtime_loaded": runtime_loaded,
            "generation": generation,
            "data_scope": data_scope(),
            "deployment_scope": deployment_scope(),
            "shutdown_ack": True,
            "heartbeat_probe": True,
            "ipc_flow_control": FLOW_CAPABILITY,
            **process_fields,
            "code_identity": code_identity_value if code_identity_value is not None else code_identity(),
        }
    await send(hello)
    from jiuwenswarm.server.ipc.startup import await_startup_acceptance

    await await_startup_acceptance(conn, hello)
    if ready_delay > 0:
        await asyncio.sleep(ready_delay)
    await send({"kind": KIND_READINESS, "state": "AGENT_READY", "reason": ""})
    arm_stall_dump()
    while True:
        message = await recv()
        arm_stall_dump()
        kind = str(message.get("kind") or "")
        if kind == KIND_SHUTDOWN:
            await send({"kind": KIND_SHUTDOWN_DONE, "ok": True})
            return True
        if kind == KIND_HEARTBEAT:
            await send(heartbeat_reply(None, probe_id=message.get("probe_id")))
            continue
        if kind == KIND_GATEWAY_ATTACH:
            continue
        if kind == KIND_REQUEST:
            incoming = message.get("generation")
            if isinstance(incoming, int) and incoming != generation:
                continue
            if exit_on_request:
                raise StubExit("stub exit on request")
            payload = (
                message.get("payload")
                if isinstance(message.get("payload"), dict)
                else {}
            )
            request_id = str(
                payload.get("request_id") or message.get("request_id") or ""
            )
            frame_generation = incoming if isinstance(incoming, int) else generation
            await send(
                {
                    "kind": KIND_WIRE,
                    "request_id": request_id,
                    "dispatch_id": message.get("dispatch_id"),
                    "generation": frame_generation,
                    "payload": {
                        "request_id": request_id,
                        "echo": payload.get("req_method"),
                        "session_id": payload.get("session_id"),
                    },
                }
            )
            await send(
                {
                    "kind": KIND_REQUEST_DONE,
                    "request_id": request_id,
                    "dispatch_id": message.get("dispatch_id"),
                    "generation": frame_generation,
                    "ok": True,
                    "delivered": True,
                }
            )
