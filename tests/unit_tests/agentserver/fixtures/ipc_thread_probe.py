# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded thread-affinity observations for production IPC fault-injection tests."""

from __future__ import annotations

import asyncio
from functools import wraps
import os
from pathlib import Path
import threading
from typing import Any


class IpcThreadProbe:
    """Record execution locations without replacing transport behavior or payloads."""

    def __init__(self) -> None:
        self.business_thread = threading.get_ident()
        self._lock = threading.Lock()
        self._operations: dict[str, dict[str, Any]] = {}

    def record(self, operation: str, arguments: tuple) -> None:
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = None
        thread = threading.current_thread()
        kind = arguments[0].get("kind") if arguments and isinstance(arguments[0], dict) else None
        with self._lock:
            row = self._operations.setdefault(operation, {"count": 0, "threads": {}, "kinds": {}})
            row["count"] += 1
            row["threads"][str(thread.ident)] = {
                "id": thread.ident, "native_id": thread.native_id,
                "name": thread.name, "loop_id": loop_id,
            }
            if isinstance(kind, str):
                row["kinds"][kind] = row["kinds"].get(kind, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        from jiuwenswarm.server.ipc import stream

        with self._lock:
            operations = {
                name: {"count": row["count"], "threads": list(row["threads"].values()),
                       "kinds": dict(row["kinds"])}
                for name, row in self._operations.items()
            }
        return {"pid": os.getpid(), "business_thread": self.business_thread,
                "transport_source": str(Path(stream.__file__).resolve()), "operations": operations}


def install_ipc_thread_probe(patcher: Any = None) -> IpcThreadProbe:
    from jiuwenswarm.server.ipc import stream
    from jiuwenswarm.server.ipc.flow_control import ReceiveCredits
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor
    from jiuwenswarm.server.worker.diagnostics import LoopBeat
    from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher
    from jiuwenswarm.server.worker.gateway_bridge import WorkerGatewayBridge

    probe = IpcThreadProbe()

    def install(owner, name, operation, asynchronous):
        original = getattr(owner, name)
        if asynchronous:
            @wraps(original)
            async def observe(instance, *args, **kwargs):
                probe.record(operation, args)
                return await original(instance, *args, **kwargs)
        else:
            @wraps(original)
            def observe(instance, *args, **kwargs):
                probe.record(operation, args)
                return original(instance, *args, **kwargs)
        if patcher is None:
            setattr(owner, name, observe)
        else:
            patcher.setattr(owner, name, observe)

    for owner, name, operation, asynchronous in [
        (stream._BufferedConnection, "_accept_frame", "ipc.accept", True),
        (stream._BufferedConnection, "_recv", "ipc.receive", True),
        (stream._BufferedConnection, "_close_buffer", "ipc.close", False),
        (stream.IpcConnection, "_probe_heartbeat", "ipc.probe", True),
        (stream.IpcConnection, "_send_heartbeats", "ipc.timer", True),
        (stream.StreamConnection, "_send", "ipc.send", True),
        (stream.StreamConnection, "_recv_frame", "stream.read", True),
        (stream.StreamConnection, "send_direct", "ipc.control_write", False),
        (stream.PipeConnection, "_send", "ipc.send", True),
        (stream.PipeConnection, "_read_loop", "pipe.native_read", False),
        (stream.PipeConnection, "_send_bytes_locked", "pipe.native_write", False),
        (stream.PipeConnection, "send_direct", "ipc.control_write", False),
        (ReceiveCredits, "handle", "ipc.credit", False),
        (WorkerGatewayBridge, "acknowledge", "ipc.delivery_ack", False),
        (WorkerGatewayBridge, "send", "business.publish", True),
        (WorkerDispatcher, "handle", "business.dispatch", True),
        (LoopBeat, "beat", "business.beat", False),
        (RuntimeSupervisor, "_handle", "business.gateway", True),
    ]:
        install(owner, name, operation, asynchronous)
    return probe


def assert_ipc_thread_affinity(report: dict[str, Any], *, worker: bool, pipe: bool) -> None:
    operations = report["operations"]
    required = {"ipc.accept", "ipc.receive", "ipc.send", "ipc.credit", "ipc.control_write"}
    if worker:
        required.add("ipc.delivery_ack")
        business = {"business.dispatch", "business.publish", "business.beat"}
        assert operations["ipc.delivery_ack"]["count"] >= 601
    else:
        required.update({"ipc.probe", "ipc.timer", "ipc.close"})
        business = {"business.gateway"}
    io_threads = set()
    io_loops = set()
    for name in required:
        assert operations[name]["count"] > 0, name
        for thread in operations[name]["threads"]:
            assert thread["name"] == "runtime-ipc-loop", (name, thread)
            assert thread["id"] != report["business_thread"], (name, thread)
            assert thread["loop_id"] is not None
            io_threads.add(thread["id"])
            io_loops.add(thread["loop_id"])
    assert len(io_threads) == len(io_loops) == 1
    for name in business:
        assert {thread["id"] for thread in operations[name]["threads"]} == {report["business_thread"]}, name
    if pipe:
        for name, prefix in [("pipe.native_read", "runtime-ipc-read"), ("pipe.native_write", "runtime-ipc-write")]:
            for thread in operations[name]["threads"]:
                assert thread["name"].startswith(prefix), (name, thread)
                assert thread["id"] not in io_threads | {report["business_thread"]}
                assert thread["loop_id"] is None
    else:
        assert {thread["id"] for thread in operations["stream.read"]["threads"]} == io_threads
