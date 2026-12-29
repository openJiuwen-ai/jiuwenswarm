# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Cancellation must preserve cleanup failures and prevent further execution."""

import asyncio
import sys
from types import SimpleNamespace

import pytest

from jiuwenbox.enclio import CommandRequest, Deployment, LiteSandboxEngine, Mount, RunResult, SandboxPolicy


@pytest.fixture
def engine(monkeypatch):
    import jiuwenbox.enclio._engine as module

    engine = LiteSandboxEngine(Deployment(
        runtime_mounts=(Mount("/usr", "/usr", mode="ro"),), python=sys.executable, max_concurrent=1,
    ))
    # Exercise the public coroutine and admission logic without launching Linux processes.
    monkeypatch.setattr(module, "platform", SimpleNamespace(system=lambda: "Linux", machine=lambda: "test"))
    monkeypatch.setattr(engine, "_compile", lambda *_: "")
    return engine


def cleanup_failure(run_id):
    return RunResult(
        run_id, "cleanup_error", stdout=b"partial\xff", stderr=b"diagnostic", command_started=True,
        cleanup_complete=False, error_stage="cleanup", error_code="cleanup_unconfirmed", initial_status="cancelled",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_count", [1, 3])
async def test_task_cancellation_preserves_cleanup_failure(engine, monkeypatch, cancel_count):
    started, cleaning, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    outcomes = []

    async def execute(payload, data, stop):
        started.set()
        await stop.wait()
        cleaning.set()
        await finish.wait()
        result = cleanup_failure(payload.run_id)
        outcomes.append(result)
        return result

    monkeypatch.setattr(engine, "_execute", execute)
    task = asyncio.create_task(engine.run(SandboxPolicy(), CommandRequest(("/bin/true",))))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    await asyncio.wait_for(cleaning.wait(), 1)
    for _ in range(cancel_count - 1):
        task.cancel()
        await asyncio.sleep(0)
    assert not task.done()
    finish.set()
    result = await asyncio.wait_for(task, 1)
    assert result is outcomes[0]
    assert not task.cancelled()


@pytest.mark.asyncio
async def test_cancellation_after_worker_finishes_preserves_cleanup_failure(engine, monkeypatch):
    outcomes = []

    async def execute(payload, data, stop):
        result = cleanup_failure(payload.run_id)
        outcomes.append(result)
        # Cancel before shield's completion callback resumes the caller.
        asyncio.get_running_loop().call_soon(task.cancel)
        return result

    monkeypatch.setattr(engine, "_execute", execute)
    task = asyncio.create_task(engine.run(SandboxPolicy(), CommandRequest(("/bin/true",))))
    assert await asyncio.wait_for(task, 1) is outcomes[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancellation", ["task", "event", "none"])
async def test_cleanup_failure_blocks_queued_and_later_runs(engine, monkeypatch, tmp_path, cancellation):
    started, finish, queued_waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    stop = asyncio.Event()
    outcomes, calls = [], []
    acquire = engine._slots.acquire
    claims = 0

    async def claim():
        nonlocal claims
        claims += 1
        if claims == 2:
            queued_waiting.set()
        return await acquire()

    async def execute(payload, data, internal_stop):
        calls.append(payload.run_id)
        if len(calls) == 1:
            started.set()
            if cancellation != "none":
                await internal_stop.wait()
            await finish.wait()
            result = cleanup_failure(payload.run_id)
            outcomes.append(result)
            return result
        (tmp_path / "unexpected-execution").touch()
        return RunResult(payload.run_id, "exited", exit_code=0)

    monkeypatch.setattr(engine._slots, "acquire", claim)
    monkeypatch.setattr(engine, "_execute", execute)
    policy, command = SandboxPolicy(), CommandRequest(("/bin/true",))
    first = asyncio.create_task(engine.run(policy, command, cancel=stop))
    await asyncio.wait_for(started.wait(), 1)
    queued = asyncio.create_task(engine.run(policy, command))
    await asyncio.wait_for(queued_waiting.wait(), 1)
    if cancellation == "task":
        first.cancel()
    elif cancellation == "event":
        stop.set()
    finish.set()
    first_result, queued_result = await asyncio.wait_for(
        asyncio.gather(first, queued, return_exceptions=True), 1,
    )
    later_result = await engine.run(policy, command)
    assert not (tmp_path / "unexpected-execution").exists()
    assert len(calls) == 1
    assert first_result is outcomes[0]
    for result in (queued_result, later_result):
        assert (result.status, result.error_stage, result.error_code, result.command_started) == (
            "setup_error", "engine", "cleanup_required", False,
        )
        assert result.cleanup_complete
    assert queued_result.run_id != later_result.run_id


@pytest.mark.asyncio
async def test_successful_cleanup_propagates_cancellation_and_allows_reuse(engine, monkeypatch):
    started = asyncio.Event()
    calls = []

    async def execute(payload, data, stop):
        calls.append(payload.run_id)
        if len(calls) == 1:
            started.set()
            await stop.wait()
            return RunResult(payload.run_id, "cancelled")
        return RunResult(payload.run_id, "exited", exit_code=0)

    monkeypatch.setattr(engine, "_execute", execute)
    policy, command = SandboxPolicy(), CommandRequest(("/bin/true",))
    task = asyncio.create_task(engine.run(policy, command))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    result = await engine.run(policy, command)
    assert (result.status, result.exit_code) == ("exited", 0)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_cleanup_failure_preserves_second_inflight_run(engine, monkeypatch, tmp_path):
    engine._slots = asyncio.Semaphore(2)
    a_started, b_started, release_a, release_b, c_queued = (asyncio.Event() for _ in range(5))
    calls = []
    acquire = engine._slots.acquire
    claims = 0

    async def claim():
        nonlocal claims
        claims += 1
        if claims == 3:
            c_queued.set()
        return await acquire()

    async def execute(payload, data, stop):
        label = payload.command.argv[0]
        calls.append(label)
        if label == "A":
            a_started.set()
            await release_a.wait()
            return cleanup_failure(payload.run_id)
        assert label == "B", calls
        b_started.set()
        await release_b.wait()
        (tmp_path / "b-finished").write_text("preserved")
        return RunResult(payload.run_id, "exited", exit_code=0, command_started=True)

    monkeypatch.setattr(engine._slots, "acquire", claim)
    monkeypatch.setattr(engine, "_execute", execute)
    policy = SandboxPolicy()
    a = asyncio.create_task(engine.run(policy, CommandRequest(("A",))))
    await asyncio.wait_for(a_started.wait(), 1)
    b = asyncio.create_task(engine.run(policy, CommandRequest(("B",))))
    await asyncio.wait_for(b_started.wait(), 1)
    c = asyncio.create_task(engine.run(policy, CommandRequest(("C",))))
    await asyncio.wait_for(c_queued.wait(), 1)
    try:
        release_a.set()
        assert (await asyncio.wait_for(a, 1)).status == "cleanup_error"
        assert not b.done(), "already-running B was terminated by A's cleanup failure"
        rejected = await asyncio.wait_for(c, 1)
        later = await engine.run(policy, CommandRequest(("D",)))
        for result in (rejected, later):
            assert (result.status, result.error_code, result.command_started) == (
                "setup_error", "cleanup_required", False,
            )
        assert calls == ["A", "B"]
    finally:
        release_b.set()
    result = await asyncio.wait_for(b, 1)
    assert (result.status, result.exit_code) == ("exited", 0)
    assert (tmp_path / "b-finished").read_text() == "preserved"
