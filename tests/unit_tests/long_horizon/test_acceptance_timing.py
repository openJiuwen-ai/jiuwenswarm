# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Wall-clock accounting across verification, management, review and resume."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.long_horizon.flow import loop
from jiuwenswarm.long_horizon.flow.governance import Timings, acceptance_scope
from jiuwenswarm.long_horizon.flow.run import LHRun, TimeWindows
from jiuwenswarm.long_horizon.host.checks import CheckSpec, Verification, checks_digest
from jiuwenswarm.long_horizon.host.workspace import Candidate


def _run(tmp_path: Path, protect: bool = False) -> LHRun:
    now = time.time()
    windows = TimeWindows.for_run(now, now + 8 * 3600)
    config = SimpleNamespace(protect_acceptance_reserve=protect, process_evidence_enabled=False)
    ctx = SimpleNamespace(config=config, leader=None, epoch=0, language="en", run_id="test",
                          deadline_unix=windows.hard_deadline)
    workspace = SimpleNamespace(latest=Candidate("p1", None, "t1", commit="commit1"), s0=None,
                                scratch=AsyncMock(return_value=tmp_path), discard_scratch=AsyncMock(),
                                s0_view=lambda: tmp_path, project_matches=AsyncMock(return_value=True),
                                manifest=lambda: {})
    return LHRun(ctx, "task", "", windows, workspace, tmp_path, checks=[CheckSpec("check", "true")],
                 last_worker_text="done", handoff_commit="commit1")


def test_legacy_worker_uses_the_whole_window_without_bypassing_admission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    run = _run(tmp_path)
    monkeypatch.setattr(run.windows, "soft_remaining", lambda: 6000.0)
    assert loop.worker_timeout(run) == 6000
    run.ctx.config.protect_acceptance_reserve = True
    assert loop.worker_timeout(run) == 6000 - 1440
    run.ctx.config.protect_acceptance_reserve = False
    run.windows.soft_deadline = time.time() + 1500
    assert not loop._time_admission(run).worker_allowed


@pytest.mark.asyncio
@pytest.mark.parametrize("protect", [False, True])
@pytest.mark.parametrize("scenario", ["accepted", "check_timeout", "review_timeout", "late", "continue", "no_advice"])
async def test_acceptance_clock_and_comparable_samples_survive_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protect: bool, scenario: str,
):
    run = _run(tmp_path, protect)
    candidate = run.latest
    scope = acceptance_scope(run)
    elapsed = 0

    async def checks(specs: list[CheckSpec], **kwargs: object) -> Verification:
        nonlocal elapsed
        elapsed += 300
        status = "timeout" if scenario == "check_timeout" else "passed"
        return Verification(candidate.name, candidate.tree, checks_digest(specs), status,
                            candidate_commit=candidate.commit)

    async def advice(*args: object, **kwargs: object) -> tuple[str, str]:
        nonlocal elapsed
        elapsed += 200
        return "advice", "degraded" if scenario == "no_advice" else "available"

    async def reply(prompt: str, **kwargs: object) -> str:
        nonlocal elapsed
        elapsed += 100
        if scenario == "review_timeout":
            raise TimeoutError
        return '{"verdict":"continue"}' if scenario == "continue" else '{"verdict":"complete"}'

    finished = run.windows.soft_deadline + (1 if scenario == "late" else -1)
    monkeypatch.setattr(loop, "time", SimpleNamespace(monotonic=lambda: elapsed, time=lambda: finished))
    monkeypatch.setattr(loop, "run_checks", checks)
    monkeypatch.setattr(loop, "manager", advice)
    session = SimpleNamespace(send=reply, aclose=AsyncMock())
    monkeypatch.setattr(loop, "ScopedSession", lambda *args, **kwargs: session)
    await loop.attempt_acceptance(run, candidate)

    restored = _run(tmp_path, protect)
    restored.apply_state(json.loads((tmp_path / "state.json").read_text()))
    assert restored.timings == run.timings
    assert restored.timings.acceptance == ([300] if scenario == "check_timeout" else [600])
    assert restored.timings.reviewer == ([] if scenario.endswith("_timeout") else [100])
    expected = [(scope, candidate.tree, 600)] if scenario == "accepted" else []
    assert restored.timings.full_acceptance == expected


def test_changed_obligations_and_legacy_timings_cannot_end_cold_start(tmp_path: Path):
    run = _run(tmp_path)
    run.timings = Timings.from_dict({"acceptance": [200, 300, 400]})
    assert loop._acceptance_reserve(run) == 1440
    for tree in ("a", "b", "c"):
        run.timings.record_acceptance(acceptance_scope(run), tree, 100)
    assert loop._acceptance_reserve(run) == 600
    run.checks.append(CheckSpec("new", "true"))
    assert loop._acceptance_reserve(run) == 1440
    run.checks.pop()
    run.user_decisions.append({"answer": "only foo"})
    assert loop._acceptance_reserve(run) == 1440
