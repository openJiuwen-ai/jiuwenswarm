# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""SwarmflowWorker: the LH worker transport over native SwarmFlow sessions."""

from __future__ import annotations

import asyncio
import json

import pytest

from jiuwenswarm.long_horizon.host import scope as scope_module
from jiuwenswarm.long_horizon.host.scope import POLICY_NONE, POLICY_READ_ONLY, active_scope
from jiuwenswarm.long_horizon.host.worker import SwarmflowWorker
from jiuwenswarm.long_horizon.transport import (
    WorkerBudgetExhaustedError,
    WorkerConfigurationError,
    WorkerExecutionError,
    WorkerTimeoutError,
)


class _Run:
    run_id = "run-1"

    def __init__(self, remaining=600.0):
        self.remaining = remaining
        self.counters = {}

    def remaining_seconds(self):
        return self.remaining

    def next_call_id(self, stage):
        self.counters[stage] = self.counters.get(stage, 0) + 1
        return f"{stage}-{self.counters[stage]}"


class _Session:
    def __init__(self, facade, label, phase):
        self.facade, self.label, self.phase = facade, label, phase
        self.prompts = []
        self.closed = False
        self.scopes = []

    async def send(self, prompt, *, schema=None):
        assert schema is None  # the LH schema travels in the prompt
        scope = active_scope()
        self.scopes.append(scope)
        self.prompts.append(prompt)
        behaviour = self.facade.behaviours.pop(0) if self.facade.behaviours else "ok"
        if behaviour == "sleep":
            await asyncio.sleep(5)
        if behaviour == "none":
            return None
        scope.record.add_event("chat.tool_call", {"tool_call": {
            "tool_call_id": f"c{len(self.prompts)}", "tool_name": "grep", "arguments": {"pattern": "x"}}},
            attempt=None)
        return json.dumps({"turn": len(self.prompts)})

    async def aclose(self):
        self.closed = True


class _Facade:
    def __init__(self):
        self.sessions = []
        self.behaviours = []

    def agent_session(self, *, label=None, phase=None):
        session = _Session(self, label, phase)
        self.sessions.append(session)
        return session


@pytest.fixture
def facade(monkeypatch):
    fake = _Facade()
    monkeypatch.setattr(scope_module, "_facade", lambda: fake)
    return fake


@pytest.mark.asyncio
async def test_new_call_opens_a_scoped_session_and_writes_receipts(tmp_path, facade):
    worker = SwarmflowWorker(_Run(), phase="Understand")
    result = await worker.run(stage="clarification-proposal", prompt="Find facts", workspace=tmp_path,
                              output_dir=tmp_path / "out", read_only=True, schema={"type": "object"},
                              timeout_seconds=30)
    assert result.status == "completed" and result.exit_code == 0
    assert result.session_id == "clarification-proposal-1"
    assert [event["event_type"] for event in result.events] == ["chat.tool_call"]
    session = facade.sessions[0]
    scope = session.scopes[0]
    assert scope.policy == POLICY_READ_ONLY and scope.root == tmp_path.resolve()
    assert session.prompts[0].startswith("Read-only stage source boundary:")
    assert "Return ONLY one JSON value satisfying this JSON Schema" in session.prompts[0]
    assert (tmp_path / "out" / "final.txt").read_text(encoding="utf-8") == result.final_text
    assert json.loads((tmp_path / "out" / "result.json").read_text(encoding="utf-8"))["status"] == "completed"


@pytest.mark.asyncio
async def test_continuation_reuses_the_session_and_returns_only_its_turn(tmp_path, facade):
    worker = SwarmflowWorker(_Run())
    first = await worker.run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "1", read_only=True)
    second = await worker.run(stage="s", prompt="b", workspace=tmp_path, output_dir=tmp_path / "2", read_only=True,
                              session_id=first.session_id)
    assert len(facade.sessions) == 1
    assert second.session_id == first.session_id
    assert [event["turn"] for event in second.events] == [2]


@pytest.mark.asyncio
async def test_continuation_errors_use_the_lh_codes(tmp_path, facade):
    worker = SwarmflowWorker(_Run())
    with pytest.raises(WorkerConfigurationError) as unknown:
        await worker.run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "x", session_id="nope")
    assert unknown.value.code == "UNKNOWN_SESSION"
    first = await worker.run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "1", read_only=True)
    with pytest.raises(WorkerConfigurationError) as mismatch:
        await worker.run(stage="s", prompt="b", workspace=tmp_path, output_dir=tmp_path / "2", read_only=False,
                         session_id=first.session_id)
    assert mismatch.value.code == "CONTINUATION_IDENTITY_MISMATCH"
    with pytest.raises(WorkerConfigurationError) as policy:
        await worker.run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "3", tool_policy="all")
    assert policy.value.code == "INVALID_TOOL_POLICY"


@pytest.mark.asyncio
async def test_tool_policy_none_selects_the_tool_free_scope(tmp_path, facade):
    worker = SwarmflowWorker(_Run())
    await worker.run(stage="synthesis", prompt="a", workspace=tmp_path, output_dir=tmp_path / "1",
                     read_only=True, tool_policy="none")
    assert facade.sessions[0].scopes[0].policy == POLICY_NONE


@pytest.mark.asyncio
async def test_timeout_and_failure_map_to_worker_errors(tmp_path, facade):
    worker = SwarmflowWorker(_Run())
    facade.behaviours = ["sleep"]
    with pytest.raises(WorkerTimeoutError) as timeout:
        await worker.run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "t", timeout_seconds=0.05)
    assert timeout.value.code == "timeout" and timeout.value.result.exit_code == 124
    assert facade.sessions[0].closed  # the avatar is stopped before the timeout is reported
    with pytest.raises(WorkerConfigurationError) as reuse:
        await worker.run(stage="s", prompt="b", workspace=tmp_path, output_dir=tmp_path / "t2",
                         session_id=timeout.value.result.session_id)
    assert reuse.value.code == "UNKNOWN_SESSION"
    receipt = json.loads((tmp_path / "t" / "metadata.json").read_text(encoding="utf-8"))
    assert receipt["status"] == "timeout" and receipt["stage"] == "s"
    facade.behaviours = ["none"]
    with pytest.raises(WorkerExecutionError) as failed:
        await worker.run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "f")
    assert failed.value.code == "failed"
    assert facade.sessions[1].closed


@pytest.mark.asyncio
async def test_run_deadline_caps_and_exhausts_turns(tmp_path, facade):
    with pytest.raises(WorkerBudgetExhaustedError):
        await SwarmflowWorker(_Run(remaining=0.0)).run(stage="s", prompt="a", workspace=tmp_path,
                                                       output_dir=tmp_path / "x")
    with pytest.raises(WorkerConfigurationError):
        await SwarmflowWorker(_Run()).run(stage="s", prompt="a", workspace=tmp_path, output_dir=tmp_path / "y",
                                          timeout_seconds=float("nan"))


@pytest.mark.asyncio
async def test_idle_sessions_are_closed_lru_first_and_on_aclose(tmp_path, facade):
    worker = SwarmflowWorker(_Run(), max_sessions=2)
    for index in range(3):
        await worker.run(stage="s", prompt=str(index), workspace=tmp_path, output_dir=tmp_path / str(index))
    assert [session.closed for session in facade.sessions] == [True, False, False]
    await worker.aclose()
    assert all(session.closed for session in facade.sessions)
