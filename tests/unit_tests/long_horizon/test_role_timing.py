# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Non-coding role clocks and isolation from native sessions and ordinary workers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.llm import AssistantMessage, Model
from openjiuwen.harness.task_loop.task_loop_controller import TaskLoopController

from jiuwenswarm.long_horizon import localization
from jiuwenswarm.long_horizon.flow import feedback_routing, loop, understand
from jiuwenswarm.long_horizon.host import scope
from jiuwenswarm.long_horizon.host.context import ROLE_TURN_SECONDS, LongHorizonConfig
from jiuwenswarm.long_horizon.host.worker import SwarmflowWorker
from tests.unit_tests.long_horizon.test_acceptance_timing import _run
from tests.unit_tests.long_horizon.test_coding_scope import _model, _one_shot


@pytest.mark.asyncio
async def test_only_a_bounded_one_shot_replaces_the_native_round_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = SimpleNamespace(run_id="run", next_call_id=lambda stage: stage, config=LongHorizonConfig())
    observed = []
    wait = TaskLoopController.wait_round_completion

    async def observe(controller: TaskLoopController, timeout: float | None = None) -> dict:
        observed.append(timeout)
        return await wait(controller, timeout=timeout)

    async def stream(llm: Model, *args: Any, **kwargs: Any) -> AsyncIterator[AssistantMessage]:
        yield AssistantMessage(content="ok", finish_reason="stop")

    async def one_shot(prompt: str, **kwargs: Any) -> str:
        return (await _one_shot(_model(), prompt))["output"]

    monkeypatch.setattr(TaskLoopController, "wait_round_completion", observe)
    monkeypatch.setattr(Model, "stream", stream)
    facade = SimpleNamespace(agent=one_shot, agent_session=lambda **kw: SimpleNamespace(send=one_shot))
    monkeypatch.setattr(scope, "_facade", lambda: facade)
    for timeout in (7200, None):
        await scope.scoped_agent(run, stage="planner", prompt="plan", root=tmp_path,
                                 policy=scope.POLICY_NONE, timeout=timeout)
    # Probe the same build rail inside a session scope, then with no LH scope.
    session = scope.ScopedSession(run, stage="reviewer", root=tmp_path, policy=scope.POLICY_REVIEW)
    await session.send("review", timeout=7200)
    await one_shot("ordinary")
    assert observed == [None, 600, 600, 600]

    async def blocked(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(1)

    facade.agent = blocked
    with pytest.raises(TimeoutError):
        await scope.scoped_agent(run, stage="planner", root=tmp_path, policy=scope.POLICY_NONE,
                                 prompt="plan", timeout=0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [4000.0, 40000.0])
async def test_non_coding_roles_share_the_six_hour_ceiling_and_keep_shorter_deadlines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remaining: float,
) -> None:
    assert ROLE_TURN_SECONDS == 21600
    run = _run(tmp_path)
    run.ctx.artifacts_root = tmp_path
    run.ctx.remaining_seconds = lambda: remaining
    monkeypatch.setattr(run.windows, "soft_remaining", lambda: remaining)
    worker = SwarmflowWorker(run.ctx)
    assert worker._timeout(50000, tmp_path) == min(remaining, 21600)
    assert worker._timeout(15, tmp_path) == 15
    assert loop._side_timeout(run, 200) == min(remaining - 200, 21600)

    async def localize(view: Path, task: str, investigate: Callable, **kwargs: Any) -> dict:
        await investigate("investigate", 1)
        return {}

    call = AsyncMock(return_value=("answer", None))
    monkeypatch.setattr(localization, "localize", localize)
    monkeypatch.setattr(understand, "time", SimpleNamespace(time=lambda: 0))
    monkeypatch.setattr(understand, "scoped_agent", call)
    await understand._localize(run, str(tmp_path), "identity", remaining)
    assert call.await_args.kwargs["timeout"] == min(remaining, 21600)
    monkeypatch.setattr(feedback_routing, "scoped_agent", call)
    observation = {"observed_seconds": 100, "runs": [{}]}
    await feedback_routing._ask(run, "route", observation, "task", [{"check": "a"}])
    assert call.await_args.kwargs["timeout"] == min(remaining - 200, 21600)


@pytest.mark.asyncio
async def test_verdict_repair_recomputes_the_reviewer_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(tmp_path)
    monkeypatch.setattr(run.windows, "soft_remaining", iter([7200, 4000]).__next__)
    monkeypatch.setattr(loop, "manager", AsyncMock(return_value=("advice", "available")))
    send = AsyncMock(side_effect=["missing verdict", '{"verdict":"complete"}'])
    monkeypatch.setattr(loop, "ScopedSession", lambda *a, **kw: SimpleNamespace(send=send, aclose=AsyncMock()))
    record = await loop.review_candidate(run, run.latest, None, "acceptance")
    assert record.decision_turn == 2
    assert [item.kwargs["timeout"] for item in send.await_args_list] == [3600, 2000]
