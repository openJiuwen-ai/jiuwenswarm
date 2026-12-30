# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resident Worker native picker capability must match the trusted Front value."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.server.ipc.protocol import PROTOCOL_VERSION
from jiuwenswarm.server.ipc.startup import startup_acceptance
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.worker import service, stub


def _hello(*, capability: object = False, present: bool = True) -> dict:
    value = {
        "kind": "hello",
        "protocol": PROTOCOL_VERSION,
        "pid": 123,
        "instance": "worker",
        "generation": 3,
        "data_scope": "scope",
        "deployment_scope": "deployment",
        "code_identity": "code",
        "stub": False,
        "process_created": 1.0,
        "process_start_ticks": 42,
    }
    if present:
        value["native_picker_allowed"] = capability
    return value


def _configure_front(monkeypatch, tmp_path, *, allowed: bool):
    from jiuwenswarm.common.native_picker import policy
    from jiuwenswarm.server.supervisor import identity, identity_probe, resident_lifecycle
    from jiuwenswarm.server.supervisor import runtime_supervisor as module

    monkeypatch.setattr(policy, "native_picker_allowed", lambda: allowed)
    monkeypatch.setattr(identity, "data_scope", lambda: "scope")
    monkeypatch.setattr(identity, "deployment_scope", lambda: "deployment")
    monkeypatch.setattr(
        identity_probe, "probe_identity", AsyncMock(return_value=("code", None))
    )
    monkeypatch.setattr(
        resident_lifecycle,
        "worker_process",
        lambda *args, **kwargs: (SimpleNamespace(pid=123), 1.0),
    )
    return module


def _fake_process(pid: int = 456):
    return SimpleNamespace(
        spawn=AsyncMock(),
        stop=AsyncMock(),
        wait=AsyncMock(return_value=None),
        launch="launch",
        launch_identity="code",
        pid=pid,
        returncode=1,
    )


@pytest.mark.asyncio
async def test_resident_reuses_worker_with_same_picker_capability(monkeypatch, tmp_path):
    module = _configure_front(monkeypatch, tmp_path, allowed=True)
    hello = _hello(capability=True)
    peer = SimpleNamespace(
        recv=AsyncMock(return_value=hello),
        send=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(module, "endpoint_is_listening", lambda _path: True)
    monkeypatch.setattr(module, "try_connect", AsyncMock(return_value=peer))
    monkeypatch.setattr(module, "connect_with_retry", AsyncMock())
    spawn = Mock()
    monkeypatch.setattr(module, "WorkerProcess", spawn)
    supervisor = module.RuntimeSupervisor(
        Readiness(), socket_path=str(tmp_path / "worker"), connect_timeout=1
    )
    try:
        received, process, created = await supervisor._connect_resident()
        assert received == hello
        assert process.pid == 123 and created == 1.0
        assert supervisor._conn is peer
        spawn.assert_not_called()
        peer.send.assert_awaited_once_with(startup_acceptance(hello))
    finally:
        await peer.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed,old_allowed", [(False, True), (True, False)])
async def test_resident_picker_capability_mismatch_replaces_once(
    monkeypatch, tmp_path, allowed, old_allowed
):
    from jiuwenswarm.server.supervisor import resident_lifecycle

    module = _configure_front(monkeypatch, tmp_path, allowed=allowed)
    old_hello = _hello(capability=old_allowed)
    old_conn = SimpleNamespace(
        recv=AsyncMock(return_value=old_hello),
        send=AsyncMock(),
        close=AsyncMock(),
    )
    new_hello = _hello(capability=allowed)
    new_conn = SimpleNamespace(
        recv=AsyncMock(return_value=new_hello),
        send=AsyncMock(),
        close=AsyncMock(),
    )
    state = {"listening": True}
    monkeypatch.setattr(module, "endpoint_is_listening", lambda _path: state["listening"])
    monkeypatch.setattr(module, "try_connect", AsyncMock(return_value=old_conn))
    monkeypatch.setattr(module, "connect_with_retry", AsyncMock(return_value=new_conn))
    new_process = _fake_process()
    spawn = Mock(return_value=new_process)
    monkeypatch.setattr(module, "WorkerProcess", spawn)

    async def retire(*_args, **_kwargs):
        state["listening"] = False
        return {"kind": "shutdown.done", "ok": True}

    retire_mock = AsyncMock(side_effect=retire)
    monkeypatch.setattr(resident_lifecycle, "retire_worker", retire_mock)
    supervisor = module.RuntimeSupervisor(
        Readiness(), socket_path=str(tmp_path / "worker"), connect_timeout=1
    )
    monkeypatch.setattr(supervisor, "_watch_early_exit", AsyncMock())
    try:
        received, _, _ = await supervisor._connect_resident()
        assert received == new_hello
        retire_mock.assert_awaited_once()
        old_conn.close.assert_awaited_once()
        spawn.assert_called_once()
        new_process.spawn.assert_awaited_once()
        new_conn.send.assert_awaited_once_with(startup_acceptance(new_hello))
    finally:
        await old_conn.close()
        await new_conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capability,present",
    [(None, False), (None, True), ("false", True), (0, True), ("0", True)],
)
async def test_new_resident_with_unconfirmable_picker_capability_is_rejected(
    monkeypatch, tmp_path, capability, present
):
    module = _configure_front(monkeypatch, tmp_path, allowed=False)
    bad_conn = SimpleNamespace(
        recv=AsyncMock(return_value=_hello(capability=capability, present=present)),
        send=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(module, "endpoint_is_listening", lambda _path: False)
    monkeypatch.setattr(module, "try_connect", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "connect_with_retry", AsyncMock(return_value=bad_conn))
    process = _fake_process()
    spawn = Mock(return_value=process)
    monkeypatch.setattr(module, "WorkerProcess", spawn)
    supervisor = module.RuntimeSupervisor(
        Readiness(), socket_path=str(tmp_path / "worker"), connect_timeout=1
    )
    monkeypatch.setattr(supervisor, "_watch_early_exit", AsyncMock())
    with pytest.raises(RuntimeError, match="native picker capability could not be confirmed"):
        await supervisor._connect_resident()
    assert spawn.call_count == 1
    process.stop.assert_awaited_once()
    bad_conn.close.assert_awaited_once()
    bad_conn.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_resident_replacement_failure_keeps_worker_rejected(monkeypatch, tmp_path):
    from jiuwenswarm.server.supervisor import resident_lifecycle

    module = _configure_front(monkeypatch, tmp_path, allowed=False)
    old_conn = SimpleNamespace(
        recv=AsyncMock(return_value=_hello(capability=True)),
        send=AsyncMock(),
        close=AsyncMock(),
    )
    monkeypatch.setattr(module, "endpoint_is_listening", lambda _path: True)
    monkeypatch.setattr(module, "try_connect", AsyncMock(return_value=old_conn))
    monkeypatch.setattr(module, "connect_with_retry", AsyncMock())
    monkeypatch.setattr(
        resident_lifecycle,
        "retire_worker",
        AsyncMock(side_effect=RuntimeError("lease still held")),
    )
    spawn = Mock()
    monkeypatch.setattr(module, "WorkerProcess", spawn)
    supervisor = module.RuntimeSupervisor(
        Readiness(), socket_path=str(tmp_path / "worker"), connect_timeout=1
    )
    with pytest.raises(RuntimeError, match="lease still held"):
        await supervisor._connect_resident()
    assert supervisor._fatal is True
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_attached_picker_capability_mismatch_is_fatal(monkeypatch, tmp_path):
    from jiuwenswarm.server.supervisor import identity

    monkeypatch.setenv("JIUWEN_HARMONY_RUNTIME", "1")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_IPC", "front_loopback")
    module = _configure_front(monkeypatch, tmp_path, allowed=True)
    monkeypatch.setattr(identity, "deployment_scope", lambda: "deployment")
    hello = _hello(capability=False)
    peer = SimpleNamespace(recv=AsyncMock(return_value=hello), send=AsyncMock(), close=AsyncMock())
    front = module.RuntimeSupervisor(Readiness(), stub=False)
    front._launch_generation = 3

    async def connect():
        front._conn = peer
        return "code"

    monkeypatch.setattr(front, "_connect_attached", connect)
    with pytest.raises(RuntimeError, match="attached Worker native picker capability mismatch"):
        await front._bring_up()
    assert front._fatal is True
    peer.close.assert_awaited_once()
    peer.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_worker_hello_declares_frozen_picker_capability(monkeypatch):
    from jiuwenswarm.common import process_identity
    from jiuwenswarm.server.supervisor import identity

    monkeypatch.setattr(
        process_identity,
        "process_identity_fields",
        lambda _pid: {"process_created": 1.0, "process_start_ticks": 42},
    )
    monkeypatch.setattr(identity, "data_scope", lambda: "scope")
    monkeypatch.setattr(identity, "deployment_scope", lambda: "deployment")
    for allowed in (True, False):
        peer = SimpleNamespace(send=AsyncMock())
        hello = await service._send_hello(
            peer,
            runtime_loaded=False,
            generation=3,
            instance="worker",
            code_identity_value="code",
            native_picker_allowed_value=allowed,
        )
        assert hello["native_picker_allowed"] is allowed
        sent = peer.send.await_args.args[0]
        assert sent["native_picker_allowed"] is allowed
        assert type(sent["native_picker_allowed"]) is bool


@pytest.mark.asyncio
async def test_stub_declares_no_picker_capability(monkeypatch):
    from jiuwenswarm.common import process_identity
    from jiuwenswarm.server.supervisor import identity

    monkeypatch.setattr(
        process_identity,
        "process_identity_fields",
        lambda _pid: {"process_created": 1.0, "process_start_ticks": 42},
    )
    monkeypatch.setattr(identity, "data_scope", lambda: "scope")
    monkeypatch.setattr(identity, "deployment_scope", lambda: "deployment")
    peer = SimpleNamespace(send=AsyncMock())
    accepted = False

    async def receive():
        nonlocal accepted
        if not accepted:
            accepted = True
            return startup_acceptance(peer.send.call_args_list[0].args[0])
        return {"kind": "shutdown"}

    peer.recv = AsyncMock(side_effect=receive)
    assert await stub._serve_one(
        peer,
        generation=3,
        ready_delay=0,
        exit_on_request=False,
        runtime_loaded=False,
        instance="worker",
        code_identity_value="code",
    )
    hello = peer.send.call_args_list[0].args[0]
    assert hello["stub"] is True
    assert hello["native_picker_allowed"] is False
    assert os.getpid() == hello["pid"]
