# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shutting down the resident Runtime Worker over IPC."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.server.ipc import client
from jiuwenswarm.server.ipc.protocol import PROTOCOL_VERSION
from jiuwenswarm.server.ipc.server import IpcServer
from jiuwenswarm.server.ipc.startup import startup_acceptance
from jiuwenswarm.server.supervisor import resident_lifecycle, shutdown
from jiuwenswarm.server.supervisor.worker_process import WorkerProcess, request_resident_worker_shutdown


@pytest.mark.asyncio
async def test_request_shutdown_returns_none_without_worker(ipc_dir) -> None:
    assert await request_resident_worker_shutdown(str(ipc_dir / "runtime.sock")) is None


@pytest.mark.asyncio
async def test_request_shutdown_sends_shutdown_and_returns_pid(monkeypatch, ipc_dir) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[3]))
    path = str(ipc_dir / "runtime.sock")
    worker = WorkerProcess(path, host="127.0.0.1", port=0, stub=True)
    connection = None
    try:
        await worker.spawn()
        connection = await client.connect_with_retry(path, timeout=15)
        hello = await asyncio.wait_for(connection.recv(), 5)
        await connection.send(startup_acceptance(hello))
        assert (await asyncio.wait_for(connection.recv(), 5))["kind"] == "readiness"
        await connection.close()
        connection = None
        assert await request_resident_worker_shutdown(path) == hello["pid"]
        assert await worker.wait(timeout=1) == 0
    finally:
        if connection is not None:
            await connection.close()
        await worker.stop(timeout=2)


@pytest.mark.asyncio
@pytest.mark.parametrize("booting", [False, True])
async def test_shutdown_only_scans_for_workers_when_ipc_is_unavailable(monkeypatch, ipc_dir, booting):
    path = str(ipc_dir / "runtime.sock")
    hello = {"kind": "hello", "protocol": PROTOCOL_VERSION, "pid": 123}
    peer = AsyncMock()
    peer.recv.side_effect = [hello, {"kind": "readiness"}, {"kind": "shutdown.done", "ok": True}]
    process = Mock(pid=123)
    process.children.return_value = []
    scan = Mock(return_value={path: [(process, None)]})
    monkeypatch.setattr(shutdown, "_pending_workers", scan)
    monkeypatch.setattr(client, "try_connect", AsyncMock(return_value=None if booting else peer))
    monkeypatch.setattr(client, "endpoint_is_listening", lambda _: False)
    monkeypatch.setattr(client, "connect", AsyncMock(return_value=peer))
    monkeypatch.setattr(resident_lifecycle, "worker_process", lambda *a, **kw: (process, 1.0))
    monkeypatch.setattr(resident_lifecycle, "_wait_exit", AsyncMock())

    assert await request_resident_worker_shutdown(path) == hello["pid"]
    if booting:
        scan.assert_called_once_with([path])
        client.connect.assert_awaited_once_with(path)
    else:
        scan.assert_not_called()
    assert peer.send.await_args.args[0] == {"kind": "shutdown"}
    peer.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_request_shutdown_rejects_non_worker_endpoint(ipc_dir) -> None:
    path = str(ipc_dir / "runtime.sock")
    server = IpcServer(path)
    await server.start()

    async def _serve() -> None:
        conn = await server.accept()
        try:
            await conn.send({"kind": "something-else"})
        finally:
            await conn.close()

    serve_task = asyncio.create_task(_serve())
    try:
        with pytest.raises(RuntimeError):
            await request_resident_worker_shutdown(path)
        await asyncio.wait_for(serve_task, 2)
    finally:
        await server.close()
