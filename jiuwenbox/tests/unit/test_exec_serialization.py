# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Per-sandbox exec serialization and explicit parallel opt-out."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from jiuwenbox.models.sandbox import BackgroundExecResult, ExecResult, SandboxSpec
from jiuwenbox.server.policy_engine import PolicyEngine
from jiuwenbox.server.routes.sandbox import ExecRequest
from jiuwenbox.server.runtime.errors import PolicyValidationError
from jiuwenbox.server.sandbox_manager import (
    SandboxBackgroundExecRequest,
    SandboxExecRequest,
    SandboxManager,
)


class FakeRuntime:
    """Runtime whose exec calls block on per-sandbox gates and record overlap."""

    def __init__(self) -> None:
        self.gates: dict[str, asyncio.Event] = {}
        self.gated_commands: set[str] = {"first", "blocker"}
        self.started: dict[str, asyncio.Event] = {}
        self.exec_order: list[str] = []
        self.background_started: list[str] = []
        self.active: dict[str, int] = {}
        self.max_active: dict[str, int] = {}

    @staticmethod
    def create_blocking(*_args, **_kwargs) -> int:
        return 1

    async def is_running(self, _sandbox_id: str) -> bool:
        return True

    async def cleanup(self, _sandbox_id: str) -> None:
        return None

    async def exec(self, sandbox_id: str, request) -> ExecResult:
        command = request.command[0]
        self.exec_order.append(command)
        self.active[sandbox_id] = self.active.get(sandbox_id, 0) + 1
        self.max_active[sandbox_id] = max(
            self.max_active.get(sandbox_id, 0), self.active[sandbox_id],
        )
        started = self.started.get(sandbox_id)
        if started is not None:
            started.set()
        try:
            gate = self.gates.get(sandbox_id)
            if gate is not None and command in self.gated_commands:
                await gate.wait()
            return ExecResult(exit_code=0, stdout=command)
        finally:
            self.active[sandbox_id] -= 1

    async def exec_background(self, sandbox_id: str, request) -> BackgroundExecResult:
        self.background_started.append(request.command[0])
        return BackgroundExecResult(
            started=True,
            job_id=request.job_id,
            command=list(request.command),
            running=True,
        )

    async def list_background_jobs(self, _sandbox_id: str, **_kwargs):
        return []


async def _manager_with(tmp_path, runtime: FakeRuntime, sandbox_ids: list[str]) -> SandboxManager:
    manager = SandboxManager(
        runtime=runtime,
        policy_engine=PolicyEngine(policies_dir=tmp_path / "policies"),
        audit_logger=Mock(),
        state_dir=tmp_path / "state",
    )
    for sandbox_id in sandbox_ids:
        ref = await manager.create_sandbox(SandboxSpec(sandbox_id=sandbox_id))
        assert ref.phase.value == "ready"
    return manager


@pytest.mark.asyncio
async def test_default_exec_is_serial_per_sandbox(tmp_path) -> None:
    runtime = FakeRuntime()
    runtime.gates["sb-a"] = asyncio.Event()
    runtime.started["sb-a"] = asyncio.Event()
    manager = await _manager_with(tmp_path, runtime, ["sb-a"])

    first = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["first"])),
    )
    await runtime.started["sb-a"].wait()
    second_started = asyncio.Event()
    runtime.started["sb-a"] = second_started
    second = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["second"])),
    )
    await asyncio.sleep(0.05)

    assert runtime.exec_order == ["first"]
    assert not second_started.is_set()
    runtime.gates["sb-a"].set()
    await asyncio.gather(first, second)
    assert runtime.exec_order == ["first", "second"]
    assert runtime.max_active["sb-a"] == 1
    await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_parallel_mode_allows_overlap_within_sandbox(tmp_path) -> None:
    runtime = FakeRuntime()
    runtime.gates["sb-a"] = asyncio.Event()
    runtime.started["sb-a"] = asyncio.Event()
    manager = await _manager_with(tmp_path, runtime, ["sb-a"])

    first = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["first"])),
    )
    await runtime.started["sb-a"].wait()
    runtime.started["sb-a"] = asyncio.Event()
    parallel = await asyncio.wait_for(
        manager.exec_in_sandbox(
            "sb-a",
            SandboxExecRequest(command=["parallel"], execution_mode="parallel"),
        ),
        timeout=1.0,
    )
    assert parallel.stdout == "parallel"
    assert runtime.max_active["sb-a"] == 2
    runtime.gates["sb-a"].set()
    await first
    await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_different_sandboxes_remain_parallel_and_background_uses_same_guard(tmp_path) -> None:
    runtime = FakeRuntime()
    runtime.gates["sb-a"] = asyncio.Event()
    runtime.started["sb-a"] = asyncio.Event()
    manager = await _manager_with(tmp_path, runtime, ["sb-a", "sb-b"])

    blocker = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["blocker"])),
    )
    await runtime.started["sb-a"].wait()
    other = await asyncio.wait_for(
        manager.exec_in_sandbox("sb-b", SandboxExecRequest(command=["other"])),
        timeout=1.0,
    )
    assert other.stdout == "other"

    background = asyncio.create_task(
        manager.exec_background_in_sandbox(
            "sb-a", SandboxBackgroundExecRequest(command=["bg"], job_id="job-bg"),
        ),
    )
    await asyncio.sleep(0.05)
    assert runtime.background_started == []
    runtime.gates["sb-a"].set()
    await blocker
    await background
    assert runtime.background_started == ["bg"]
    assert runtime.max_active["sb-a"] == 1
    await asyncio.sleep(0.05)


def test_exec_request_execution_mode_validation() -> None:
    assert ExecRequest(command=["true"]).execution_mode == "serial"
    assert ExecRequest(command=["true"], execution_mode="parallel").execution_mode == "parallel"
    with pytest.raises(ValidationError):
        ExecRequest(command=["true"], execution_mode="invalid")


@pytest.mark.asyncio
async def test_delete_and_recreate_same_id_keeps_exec_serialized(tmp_path) -> None:
    """Deleting and recreating a sandbox ID must reuse the same exec lock."""
    runtime = FakeRuntime()
    runtime.gates["sb-a"] = asyncio.Event()
    runtime.started["sb-a"] = asyncio.Event()
    manager = await _manager_with(tmp_path, runtime, ["sb-a"])

    first = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["first"])),
    )
    await runtime.started["sb-a"].wait()

    await manager.delete_sandbox("sb-a")
    ref = await manager.create_sandbox(SandboxSpec(sandbox_id="sb-a"))
    assert ref.phase.value == "ready"
    runtime.started["sb-a"] = asyncio.Event()

    # The recreated sandbox must reuse the original lock and wait for first.
    second = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["second"])),
    )
    await asyncio.sleep(0.05)
    assert not runtime.started["sb-a"].is_set()
    assert runtime.exec_order == ["first"]

    runtime.gates["sb-a"].set()
    await asyncio.gather(first, second)
    assert runtime.exec_order == ["first", "second"]
    assert runtime.max_active["sb-a"] == 1


@pytest.mark.asyncio
async def test_failed_recreate_rollback_keeps_exec_lock(tmp_path) -> None:
    """A rolled-back registration must not replace the lock held by an old exec."""
    runtime = FakeRuntime()
    runtime.gates["sb-a"] = asyncio.Event()
    runtime.started["sb-a"] = asyncio.Event()
    manager = await _manager_with(tmp_path, runtime, ["sb-a"])

    first = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["first"])),
    )
    await runtime.started["sb-a"].wait()

    await manager.delete_sandbox("sb-a")
    with pytest.raises(PolicyValidationError):
        await manager.create_sandbox(
            SandboxSpec(
                sandbox_id="sb-a",
                sandbox_runtime="conch",
                stdout=str(tmp_path / "out.log"),
            ),
        )
    ref = await manager.create_sandbox(SandboxSpec(sandbox_id="sb-a"))
    assert ref.phase.value == "ready"
    runtime.started["sb-a"] = asyncio.Event()

    second = asyncio.create_task(
        manager.exec_in_sandbox("sb-a", SandboxExecRequest(command=["second"])),
    )
    await asyncio.sleep(0.05)
    assert not runtime.started["sb-a"].is_set()
    assert runtime.exec_order == ["first"]

    runtime.gates["sb-a"].set()
    await asyncio.gather(first, second)
    assert runtime.exec_order == ["first", "second"]
    assert runtime.max_active["sb-a"] == 1
