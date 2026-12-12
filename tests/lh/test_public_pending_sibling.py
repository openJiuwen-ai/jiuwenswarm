# Copyright (c) 2026 Chrys. All rights reserved.

"""Narrow sibling-pending deferral for isolated public-verification lanes.

The plugin, shared admission, native model, stage receipts and criterion store
are real. Only the native worker is scripted.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip(
    "jiuwenswarm",
    reason="native Jiuwen tests require the reviewed Jiuwen source on PYTHONPATH",
)

from jiuwenswarm.long_horizon.clarification import capture_workspace, snapshot_workspace
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable
from jiuwenswarm.long_horizon.pact.long_horizon_evidence import BenchSideCallAdmission
from jiuwenswarm.pact_core.adapters.base import TurnRequest
from jiuwenswarm.pact_core.benchmark.budget import BenchBudget
from jiuwenswarm.pact_core.benchmark.types import BenchConfig

from jiuwenswarm.lh.plugins.native import PublicRepairCap
from jiuwenswarm.lh.plugins.native_checkpoint import NativeStageRunner
from jiuwenswarm.lh.public_review import (
    PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS,
    public_failure_metadata,
)
from test_public_criterion_lanes import (
    _two_lane_events,
    _two_lane_payload,
    criterion_prompt_id,
    criterion_set,
    plugin_for,
    scripted_worker,
    snapshot_workspace_files,
    write,
)

PROMPT = "Original full public task"


def unavailable() -> dict:
    return {
        "schema": "jiuwenswarm/pact-public-verification/v1",
        "status": "unavailable",
        "reason": "free prose the scheduler must not parse",
        "checks": [],
    }


class PendingWorker:
    """Scripted native worker with a deterministic target and sibling barrier."""

    def __init__(
        self,
        workspace: Path,
        *,
        pending: set[str] | None = None,
        phase: str = "generation",
        candidates: int = 1,
        block: str | None = None,
        failure: BaseException | None = None,
        fail_criterion: str | None = None,
        failure_on_replay: bool = False,
        block_on_replay: str | None = None,
    ) -> None:
        material_dir = workspace.parent / (workspace.name + "-worker-material")
        material_dir.mkdir(parents=True, exist_ok=True)
        material = scripted_worker(material_dir)
        self.binary, self.config_template = material.binary, material.config_template
        self.source_commit = "scripted-pending-sibling"
        self.workspace = workspace
        self.pending = set(pending or ())
        self.phase = phase
        self.candidates = candidates
        self.block = block
        self.failure = failure
        self.fail_criterion = fail_criterion
        self.failure_on_replay = failure_on_replay
        self.block_on_replay = block_on_replay
        self.release = asyncio.Event()
        self.blocked = asyncio.Event()
        self.replay_release = asyncio.Event()
        self.replay_blocked = asyncio.Event()
        self.defer_gate: dict[str, asyncio.Event] = {}
        self.defer_entered: dict[str, asyncio.Event] = {}
        self.fail_after = asyncio.Event()
        self.fail_after.set()
        self.hold = asyncio.Event()
        self.hold.set()
        self.calls: list[tuple[str, str, bool]] = []
        self.counts: Counter = Counter()
        self.names: dict[Path, str] = {}
        self.cancelled: set[str] = set()

    async def run(self, **kwargs):
        output = Path(kwargs["output_dir"])
        stage = kwargs["stage"]
        prompt = kwargs["prompt"]
        criterion = self.names.get(output.parent) or criterion_prompt_id(prompt)
        self.names.setdefault(output.parent, criterion)
        investigation = stage.endswith("-investigation")
        supplement = "targeted evidence supplement" in prompt
        post_supplement = "<supplement-evidence" in prompt
        review = "-review-" in stage
        self.calls.append((criterion, stage, supplement))
        key = (criterion, stage)
        self.counts[key] += 1
        try:
            if (
                criterion == self.block_on_replay
                and investigation
                and not supplement
                and not review
                and self.counts[key] == 2
            ):
                # The fresh replay provider call entered; hold it until the
                # test cancels so cancellation is observed in flight.
                self.replay_blocked.set()
                await self.replay_release.wait()
                await self.hold.wait()
            if (
                self.failure is not None
                and criterion == self.fail_criterion
                and self.counts[key] == (2 if self.failure_on_replay else 1)
            ):
                await self.fail_after.wait()
                raise self.failure
            if criterion == self.block and investigation and not supplement:
                self.blocked.set()
                await self.release.wait()
                await self.hold.wait()
            session = kwargs["session_id"] or "native-" + uuid4().hex
            if investigation:
                reads = ["tests/other.py"] if supplement else ["src/api.py", "tests/test_api.py"]
                visible = ["src/api.py", "tests/test_api.py"]
                if criterion in self.pending and self.candidates and not supplement:
                    visible.extend(["tests/other.py", "src/extra.py"][: self.candidates])
                events = _two_lane_events(
                    self.workspace, grep_paths=visible, read_paths=reads, session=session,
                )
                final = "supplement notes" if supplement else "inspected public source"
            else:
                events = []
                blocked = (
                    criterion in self.pending
                    and not supplement
                    and not post_supplement
                    and ((self.phase == "review") == review)
                )
                if blocked:
                    # Optional deterministic gate proving the lane registered
                    # its deferral before the next queued original starts.
                    self.defer_entered.setdefault(criterion, asyncio.Event()).set()
                    gate = self.defer_gate.get(criterion)
                    if gate is not None:
                        await gate.wait()
                final = json.dumps(
                    unavailable() if blocked else _two_lane_payload(criterion, "tests/test_api.py")
                )
            write(output / "metadata.json", {
                "stage": stage, "status": "completed", "session_id": session,
                "read_only": True, "tool_policy": kwargs.get("tool_policy", "configured"),
            })
            write(output / "terminal-result.json", {"status": "completed", "session_id": session})
            return SimpleNamespace(
                final_text=final, events=events, session_id=session,
                usage={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                status="completed", exit_code=0,
            )
        except asyncio.CancelledError:
            self.cancelled.add(criterion)
            raise


class Arm:
    """Real plugin/admission/snapshot group with one scripted worker."""

    def __init__(self, tmp_path: Path, git_repo_factory, *, count: int, limit: int, worker) -> None:
        repo = git_repo_factory(tmp_path / "public-repo")
        snapshot_workspace_files(repo)
        (repo / "src/extra.py").write_text("def extra():\n    return 2\n")
        (repo / "tests/other.py").write_text("def test_other():\n    assert True\n")
        self.snapshot = capture_workspace(repo, tmp_path / "frozen")
        self.workspace = snapshot_workspace(self.snapshot)
        self.worker = worker
        self.worker.workspace = self.workspace
        self.worker.names.clear()
        self.criteria = criterion_set(count)
        self.budget = BenchBudget(
            tmp_path / "budget",
            BenchConfig(task_id="pending-sibling", trial_id="t", budget_seconds=600, max_role_calls=limit),
            "work",
        )
        self.deadline = time.time() + 500
        self.inner = BenchSideCallAdmission(
            self.budget, deadline=self.deadline, workdir=self.workspace,
            adapter_id="pending-sibling", stop_requested=lambda: False,
        )
        self.plugin = plugin_for(worker, self.workspace)
        self.admission = PublicRepairCap(self.inner, SideCallBudgetExhausted, attempts=3)
        self.context = SimpleNamespace(
            snapshot=self.snapshot, deadline=self.deadline, session_dir=tmp_path / "session",
            admission=self.admission, session_id="pending-sibling",
        )
        self.runner: NativeStageRunner | None = None

    async def prepare(self) -> "Arm":
        self.runner = await self.plugin.planning_runner(self.context, PROMPT)
        assert self.runner.public_concurrency == 4
        assert self.runner.public_runner_factory is not None
        return self

    async def run(self):
        assert self.runner is not None
        return await self.runner.generate_public_verification(
            PROMPT, acceptance_criteria=self.criteria
        )

    def outer_key(self, index: int) -> str:
        assert self.runner is not None
        full = [criterion.model_dump(mode="json") for criterion in self.criteria]
        return self.runner._public_key(self.runner._public_inputs(PROMPT, full, full[index - 1]))

    def outer_rows(self) -> list[dict]:
        assert self.runner is not None
        rows = []
        for path in self.runner.checkpoint.root.glob("*.json"):
            row = json.loads(path.read_text())
            if str(row.get("stage", "")).startswith("public-criterion:"):
                rows.append(row)
        return rows

    def target_child(self):
        assert self.runner is not None
        wanted = next(iter(self.worker.pending), None)
        for child in self.runner._public_lane_runners:
            if self.worker.names.get(Path(child.output_dir)) == wanted:
                return child
        raise AssertionError("target child was not created")


def _install_state_hook(
    monkeypatch, arm: Arm, *, before_release=None, wait_for_sibling: asyncio.Event | None = None,
    pause_after_release: asyncio.Event | None = None,
) -> asyncio.Event:
    """Run test code where PlanningCalls publishes the target's failed state."""
    from jiuwenswarm.lh.planning_calls import PlanningCalls

    original = PlanningCalls._state
    fired = asyncio.Event()

    async def state(self, call, value):
        if value == "failed" and call.stage == "public-criterion" and not fired.is_set():
            fired.set()
            if before_release is not None:
                before_release()
            arm.worker.release.set()
            if wait_for_sibling is not None:
                await wait_for_sibling.wait()
            if pause_after_release is not None:
                await pause_after_release.wait()
        return await original(self, call, value)

    monkeypatch.setattr(PlanningCalls, "_state", state)
    return fired


def _count(worker: PendingWorker, criterion: str, stage: str, *, optional: bool | None = None) -> int:
    return sum(
        1 for item_criterion, item_stage, item_optional in worker.calls
        if item_criterion == criterion and item_stage == stage
        and (optional is None or item_optional is optional)
    )


def _worker(tmp_path: Path, *, block: str | None = None, **kwargs) -> PendingWorker:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return PendingWorker(workspace, block=block, **kwargs)


def _capture_projection(arm: Arm) -> list[str | None]:
    """Observe the real admission projection result without changing it."""
    captured: list[str | None] = []
    original = arm.inner.optional_pair_stop

    def project(*args, **kwargs):
        value = original(*args, **kwargs)
        captured.append(value)
        return value

    arm.inner.optional_pair_stop = project
    return captured


def _preconsume_upstream_review(arm: Arm) -> None:
    """Finish one real review-purpose ticket already admitted upstream.

    A review/purpose call turns off ``BenchBudget``'s independent reserve. That
    lets the three-criterion group fill the ledger exactly to zero instead of
    losing its last mandatory call to ``review_reserved``; the replay preflight
    then sees the true ``role_budget_exhausted`` boundary.
    """
    request = TurnRequest(
        role="reviewer",
        prompt="upstream feedback already admitted",
        workdir=arm.workspace,
        timeout_seconds=60,
        deadline=arm.deadline,
    )
    call_id, _, stop = arm.budget.start_call(
        request, adapter_id="upstream-review", purpose="feedback", deadline=arm.deadline,
    )
    assert call_id is not None and stop is None
    arm.budget.finish_call(call_id, status="completed")


def _assert_joined(arm: Arm, snapshot: dict) -> None:
    """Every lane, planning call, and budget ticket is joined."""
    assert arm.runner is not None
    assert arm.runner.calls.active == {}
    assert all(
        call.state not in {"running", "registered", "paused_joined"}
        for call in arm.runner.calls.history.values()
    )
    assert all(call["status"] != "started" for call in snapshot["calls"])
    assert not any(
        task.get_name() == "public-criterion-lanes" for task in asyncio.all_tasks()
    )


@pytest.mark.parametrize("phase", ["generation", "review"])
def test_replay_projects_the_exact_shipping_stage_sequence(
    tmp_path, git_repo_factory, monkeypatch, phase,
):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"}, phase=phase)
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=40, worker=worker).prepare()
        generation = (
            "public-verification-ac1-investigation", "public-verification-ac1-synthesis",
        )
        review = (
            "public-verification-review-ac1-investigation", "public-verification-review-ac1-synthesis",
        )
        expected = (
            generation[0],
            generation[1],
            (*generation, *review) if phase == "generation" else (*review, *review),
        )
        captured = []
        original = arm.inner.optional_pair_stop

        def project(first, second, *, following_stages=()):
            captured.append((first, second, tuple(following_stages)))
            return original(first, second, following_stages=following_stages)

        arm.inner.optional_pair_stop = project
        _install_state_hook(monkeypatch, arm)
        value, _ = await asyncio.wait_for(arm.run(), 20)
        assert value.status == "ready"
        assert captured[0] == expected

    asyncio.run(main())


@pytest.mark.parametrize("phase", ["generation", "review"])
def test_pending_sibling_defers_then_replays_once(tmp_path, git_repo_factory, monkeypatch, phase):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"}, phase=phase)
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=40, worker=worker).prepare()
        _install_state_hook(monkeypatch, arm)
        value, usage = await asyncio.wait_for(arm.run(), 20)
        assert value.status == "ready"
        assert arm.runner.public_review_completed == {"ac1", "ac2", "ac3"}
        assert len(arm.outer_rows()) == 3
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 2
        assert _count(
            worker, "ac1", "public-verification-review-ac1-investigation", optional=False,
        ) == (1 if phase == "generation" else 2)
        supplement_stage = (
            "public-verification-ac1-investigation"
            if phase == "generation"
            else "public-verification-review-ac1-investigation"
        )
        assert _count(worker, "ac1", supplement_stage, optional=True) == 1
        # The failed first attempt remains in the aggregate usage.
        assert usage["input_tokens"] == len(worker.calls)
        assert usage["output_tokens"] == len(worker.calls)
        assert usage["total_tokens"] == 2 * len(worker.calls)
        target_usage = next(
            row["payload"]["original_usage"]
            for row in arm.outer_rows()
            if row["stage"] == arm.outer_key(1)
        )
        target_calls = sum(1 for item in worker.calls if item[0] == "ac1")
        assert (target_usage["input_tokens"], target_usage["output_tokens"]) == (
            target_calls, target_calls,
        )
        stored = tuple(
            sum(row["payload"]["original_usage"][key] for row in arm.outer_rows())
            for key in ("input_tokens", "output_tokens")
        )
        assert stored == (usage["input_tokens"], usage["output_tokens"])
        assert worker.cancelled == set()

    asyncio.run(main())


def test_two_pending_siblings_fail_without_replay(tmp_path, git_repo_factory):
    async def main():
        worker = _worker(tmp_path, pending={"ac1", "ac2"})
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=24, worker=worker).prepare()
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert arm.runner.public_review_completed == set()
        assert arm.outer_rows() == []
        for criterion in ("ac1", "ac2"):
            assert _count(worker, criterion, "public-verification-ac1-investigation") == 1
            assert _count(worker, criterion, "public-verification-ac1-synthesis") == 1
            assert _count(worker, criterion, "public-verification-ac1-investigation", optional=True) == 0
        assert worker.cancelled == set()

    asyncio.run(main())


def test_second_deferral_parks_both_and_keeps_the_other_lanes(tmp_path, git_repo_factory):
    async def main():
        worker = _worker(tmp_path, pending={"ac1", "ac2"}, block="ac3")
        worker.defer_entered = {name: asyncio.Event() for name in ("ac1", "ac2")}
        worker.defer_gate = {name: asyncio.Event() for name in ("ac1", "ac2")}
        arm = await Arm(tmp_path, git_repo_factory, count=5, limit=40, worker=worker).prepare()
        arm.runner.public_concurrency = 2
        task = asyncio.create_task(arm.run())
        await asyncio.wait_for(
            asyncio.gather(*(worker.defer_entered[name].wait() for name in ("ac1", "ac2"))),
            10,
        )
        worker.defer_gate["ac1"].set()
        await asyncio.wait_for(worker.blocked.wait(), 10)
        worker.defer_gate["ac2"].set()
        # The second authenticated deferral closes the single replay and parks
        # both original criteria; it no longer ends the group. ac3 stays in
        # flight, and the free lane reviews the queued ac4 and ac5 meanwhile.
        waited_until = time.monotonic() + 10
        while not {"ac4", "ac5"} <= arm.runner.public_review_completed:
            assert time.monotonic() < waited_until and not task.done()
            await asyncio.sleep(0.01)
        assert worker.cancelled == set()
        worker.release.set()
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(task, 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert worker.cancelled == set()
        assert arm.runner.public_review_completed == {"ac3", "ac4", "ac5"}
        assert len(arm.outer_rows()) == 3
        for criterion in ("ac1", "ac2"):
            assert _count(worker, criterion, "public-verification-ac1-investigation") == 1
            assert _count(worker, criterion, "public-verification-ac1-synthesis") == 1
            assert _count(worker, criterion, "public-verification-ac1-investigation", optional=True) == 0
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


@pytest.mark.parametrize(("candidates", "expected"), [(0, "no_candidate"), (2, "ambiguous_candidate")])
def test_non_sibling_decisions_never_retry(tmp_path, git_repo_factory, candidates, expected):
    async def main():
        worker = _worker(tmp_path, pending={"ac1"}, candidates=candidates)
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=24, worker=worker).prepare()
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value)[:2] == ("generation", "evidence_unavailable")
        target = arm.target_child()
        assert target.public_supplement_decision("ac1", "generation") == expected
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert "ac1" not in arm.runner.public_review_completed

    asyncio.run(main())


def test_phase_deadline_shortfall_never_calls_again(tmp_path, git_repo_factory, monkeypatch):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=24, worker=worker).prepare()

        def expire_child():
            arm.target_child()._deadline = time.monotonic() - 1

        _install_state_hook(monkeypatch, arm, before_release=expire_child)
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert arm.runner.public_review_completed == {"ac2", "ac3"}

    asyncio.run(main())


def test_missing_original_child_deadline_never_replays(tmp_path, git_repo_factory, monkeypatch):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=24, worker=worker).prepare()

        def remove_deadline():
            del arm.target_child()._deadline

        _install_state_hook(monkeypatch, arm, before_release=remove_deadline)
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value)[:2] == ("generation", "evidence_unavailable")
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0

    asyncio.run(main())


@pytest.mark.parametrize("phase", ["generation", "review"])
def test_quota_shortfall_never_calls_again(tmp_path, git_repo_factory, monkeypatch, phase):
    async def main():
        limit = 12 if phase == "generation" else 14
        worker = _worker(tmp_path, block="ac2", pending={"ac1"}, phase=phase)
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=limit, worker=worker).prepare()
        _install_state_hook(monkeypatch, arm)
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value)[1] == "evidence_unavailable"
        optional_stage = (
            "public-verification-ac1-investigation"
            if phase == "generation"
            else "public-verification-review-ac1-investigation"
        )
        assert _count(worker, "ac1", optional_stage, optional=True) == 0
        assert _count(worker, "ac1", optional_stage, optional=False) == 1
        assert arm.runner.public_review_completed == {"ac2", "ac3"}
        assert len(arm.budget.snapshot()["calls"]) <= limit

    asyncio.run(main())


def test_replay_projection_just_below_allowance_keeps_original_failure(
    tmp_path, git_repo_factory, monkeypatch,
):
    """One call short of the reserve-safe projection is a normal quota denial."""

    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        # The group spends 10 real calls. With 6 left, the independent review
        # reserve rejects the replay projection before the allowance of 7.
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=16, worker=worker).prepare()
        _install_state_hook(monkeypatch, arm)
        projections = _capture_projection(arm)
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert projections == ["review_reserved"]
        assert arm.runner.public_review_completed == {"ac2", "ac3"}
        assert len(arm.budget.snapshot()["calls"]) == 10
        assert len(worker.calls) == 10
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_replay_projection_at_allowance_replays_once(
    tmp_path, git_repo_factory, monkeypatch,
):
    """Exactly the reserve-safe allowance admits the one replay and nothing more."""

    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=17, worker=worker).prepare()
        _install_state_hook(monkeypatch, arm)
        projections = _capture_projection(arm)
        value, _ = await asyncio.wait_for(arm.run(), 20)
        assert value.status == "ready"
        assert projections == [None, None]
        assert arm.runner.public_review_completed == {"ac1", "ac2", "ac3"}
        assert len(arm.budget.snapshot()["calls"]) == 16
        assert len(worker.calls) == 16
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 2
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 1
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_zero_remaining_budget_preserves_original_failure(
    tmp_path, git_repo_factory, monkeypatch,
):
    """A real zero-call ledger is a local capacity denial, not a hard stop.

    At ``max_role_calls=11`` the three-criterion group would leave zero calls.
    The group spends ten calls; one real review-purpose ticket is already in the
    durable ledger upstream. That ticket disables ``BenchBudget``'s independent
    reserve, so the group's tenth call is admitted and the replay preflight sees
    exactly zero remaining instead of being refused at ``review_reserved``.
    """

    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=11, worker=worker).prepare()
        _preconsume_upstream_review(arm)
        _install_state_hook(monkeypatch, arm)
        projections = _capture_projection(arm)
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        snapshot = arm.budget.snapshot()
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert projections == ["role_budget_exhausted"]
        assert arm.budget.config.max_role_calls == 11
        assert len(snapshot["calls"]) == 11
        assert arm.budget.config.max_role_calls - len(snapshot["calls"]) == 0
        assert sum(call["purpose"] == "feedback" and call["status"] == "completed"
                   for call in snapshot["calls"]) == 1
        assert arm.runner.public_review_completed == {"ac2", "ac3"}
        assert len(worker.calls) == 10
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        _assert_joined(arm, snapshot)

    asyncio.run(main())


def test_replay_waits_for_genuine_sibling_result_despite_catch_race(
    tmp_path, git_repo_factory, monkeypatch,
):
    """A sibling saves its checked result between guard rejection and catch."""

    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=40, worker=worker).prepare()
        sibling_evaluated = asyncio.Event()
        original = arm.runner.cached
        expected = arm.runner._public_inputs(
            PROMPT,
            [criterion.model_dump(mode="json") for criterion in arm.criteria],
            arm.criteria[1].model_dump(mode="json"),
        )

        async def cached(stage, inputs, kind, invoke, validate, **kwargs):
            result = await original(stage, inputs, kind, invoke, validate, **kwargs)
            if stage == "public-criterion" and inputs == expected:
                sibling_evaluated.set()
            return result

        arm.runner.cached = cached
        _install_state_hook(monkeypatch, arm, wait_for_sibling=sibling_evaluated)
        value, usage = await asyncio.wait_for(arm.run(), 20)
        assert value.status == "ready"
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 2
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 1
        assert usage["input_tokens"] == len(worker.calls)

    asyncio.run(main())


def test_warm_sibling_cache_is_not_genuine_progress(tmp_path, git_repo_factory):
    async def main():
        worker = _worker(tmp_path)
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=24, worker=worker).prepare()
        value, _ = await asyncio.wait_for(arm.run(), 20)
        assert value.status == "ready"
        for path in arm.runner.checkpoint.root.glob("*.json"):
            if json.loads(path.read_text()).get("stage") == arm.outer_key(1):
                path.unlink()
        arm.runner.public_review_completed = set()
        arm.runner.public_concurrency = 1
        worker.pending = {"ac1"}
        worker.candidates = 1
        worker.calls.clear()
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value)[:2] == ("generation", "evidence_unavailable")
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert _count(worker, "ac2", "public-verification-ac1-investigation") == 0
        assert "ac1" not in arm.runner.public_review_completed

    asyncio.run(main())


def test_consumed_supplement_is_not_a_deferral(tmp_path, git_repo_factory):
    async def main():
        from jiuwenswarm.long_horizon.clarification import JiuwenClarificationModel

        worker = _worker(tmp_path)
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=24, worker=worker).prepare()
        warm = PendingWorker(
            arm.workspace, pending={"ac1"}, candidates=1,
        )
        warm.binary, warm.config_template = worker.binary, worker.config_template
        model = JiuwenClarificationModel(
            worker=warm,
            snapshot=arm.snapshot,
            output_dir=arm.context.session_dir / "warmup",
            consumption_root=arm.context.session_dir / "public-supplement-consumption",
        )
        value, _ = await model.generate_public_verification(
            PROMPT, acceptance_criteria=(arm.criteria[0],)
        )
        assert value.status == "ready"
        assert len(list((arm.context.session_dir / "public-supplement-consumption").glob(
            "public-supplement-*.json"
        ))) == 1

        worker.pending = {"ac1"}
        worker.candidates = 1
        worker.calls.clear()
        with pytest.raises(PublicEvidenceUnavailable) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert public_failure_metadata(raised.value)[:2] == ("generation", "evidence_unavailable")
        target = arm.target_child()
        assert target.public_supplement_decision("ac1", "generation") == "consumed"
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1
        assert "ac1" not in arm.runner.public_review_completed

    asyncio.run(main())


def test_unexpected_projection_exception_propagates(tmp_path, git_repo_factory, monkeypatch):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=24, worker=worker).prepare()
        separate = PermissionError("projection storage unavailable")

        def fail(*args, **kwargs):
            raise separate

        arm.inner.optional_pair_stop = fail
        _install_state_hook(monkeypatch, arm)
        with pytest.raises(PermissionError) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert raised.value is separate
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1

    asyncio.run(main())


def test_optional_stop_exception_propagates_before_projection(
    tmp_path, git_repo_factory, monkeypatch,
):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=24, worker=worker).prepare()
        separate = PermissionError("original admission stop unavailable")
        checks: list[str] = []
        projections: list[tuple] = []

        def install_after_original_failure():
            child = arm.target_child()
            assert child.side_call_admission is arm.admission
            # Both local refusals are already true: the public-review margin
            # has expired and the child monotonic deadline is past.
            arm.context.deadline = (
                time.time() + PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS - 1.0
            )
            child._deadline = time.monotonic() - 1

            def stop(stage):
                checks.append(stage)
                raise separate

            def project(*args, **kwargs):
                projections.append((args, kwargs))
                raise AssertionError("quota projection must not run after an original stop")

            arm.inner.raise_if_optional_stopped = stop
            arm.inner.optional_pair_stop = project

        _install_state_hook(
            monkeypatch, arm, before_release=install_after_original_failure,
        )
        with pytest.raises(PermissionError) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert raised.value is separate
        assert checks == ["public-verification-ac1"]
        assert projections == []
        assert arm.runner.public_review_completed == {"ac2", "ac3"}
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac1", "public-verification-ac1-synthesis") == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert sum(1 for criterion, _, _ in worker.calls if criterion == "ac1") == 2

    asyncio.run(main())


def test_replay_failure_keeps_original_non_first_criterion_index(
    tmp_path, git_repo_factory, monkeypatch,
):
    async def main():
        separate = PermissionError("replay native root unavailable")
        worker = _worker(
            tmp_path, block="ac1", pending={"ac2"}, failure=separate,
            fail_criterion="ac2", failure_on_replay=True,
        )
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=24, worker=worker).prepare()
        _install_state_hook(monkeypatch, arm)
        with pytest.raises(PermissionError) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert raised.value is separate
        assert public_failure_metadata(raised.value) == ("generation", "unknown", 2)
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1

    asyncio.run(main())


def test_separate_failure_alongside_deferred_is_not_masked(tmp_path, git_repo_factory, monkeypatch):
    async def main():
        separate = ValueError("separate lane failure")
        worker = _worker(
            tmp_path, block="ac2", pending={"ac1"}, failure=separate,
            fail_criterion="ac3",
        )
        worker.fail_after.clear()
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=24, worker=worker).prepare()

        def release_sentinel():
            worker.fail_after.set()

        _install_state_hook(monkeypatch, arm, before_release=release_sentinel)
        with pytest.raises(ValueError) as raised:
            await asyncio.wait_for(arm.run(), 20)
        assert raised.value is separate
        assert _count(worker, "ac1", "public-verification-ac1-investigation") == 1

    asyncio.run(main())


def test_external_cancel_alongside_deferred_stays_cancelled(
    tmp_path, git_repo_factory, monkeypatch,
):
    async def main():
        worker = _worker(tmp_path, block="ac2", pending={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=24, worker=worker).prepare()
        pause = asyncio.Event()
        fired = _install_state_hook(monkeypatch, arm, pause_after_release=pause)
        task = asyncio.create_task(arm.run())
        await asyncio.wait_for(fired.wait(), 10)
        task.cancel()
        pause.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 20)
        assert task.cancelled()
        assert "ac1" not in arm.runner.public_review_completed

    asyncio.run(main())


def test_cancel_after_deferral_registration_joins_running_sibling(
    tmp_path, git_repo_factory,
):
    """Cancel only after the deferral registered and the next worker started."""

    async def main():
        worker = _worker(tmp_path, pending={"ac1"}, block="ac3")
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=40, worker=worker).prepare()
        # One serial lane makes the next queued original an exact witness: ac2
        # can only complete after ac1's deferral returned to the lane, and ac3
        # can only block after ac2's successful checkpoint was saved.
        arm.runner.public_concurrency = 1
        task = asyncio.create_task(arm.run())
        await asyncio.wait_for(worker.blocked.wait(), 20)
        assert arm.runner.public_review_completed == {"ac2"}
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 20)
        assert task.cancelled()
        assert worker.cancelled == {"ac3"}
        assert arm.runner.public_review_completed == {"ac2"}
        rows = arm.outer_rows()
        assert [row["stage"] for row in rows] == [arm.outer_key(2)]
        assert arm.outer_key(1) not in {row["stage"] for row in rows}
        assert arm.outer_key(3) not in {row["stage"] for row in rows}
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert _count(worker, "ac2", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac2", "public-verification-review-ac1-synthesis") == 1
        assert _count(worker, "ac3", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac3", "public-verification-ac1-synthesis") == 0
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_cancel_during_replay_provider_call_joins_everything(
    tmp_path, git_repo_factory, monkeypatch,
):
    """Cancel while the admitted fresh replay provider call is in flight."""

    async def main():
        worker = _worker(
            tmp_path, pending={"ac1"}, block="ac2", block_on_replay="ac1",
        )
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=13, worker=worker).prepare()
        _install_state_hook(monkeypatch, arm)
        task = asyncio.create_task(arm.run())
        await asyncio.wait_for(worker.replay_blocked.wait(), 20)
        # The replay provider call is the second ac1 generation investigation.
        # ac2 completed after the deferral and its checkpoint is already durable.
        assert arm.runner.public_review_completed == {"ac2"}
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 20)
        assert task.cancelled()
        assert worker.cancelled == {"ac1"}
        assert arm.runner.public_review_completed == {"ac2"}
        rows = arm.outer_rows()
        assert [row["stage"] for row in rows] == [arm.outer_key(2)]
        assert arm.outer_key(1) not in {row["stage"] for row in rows}
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=False) == 2
        assert _count(worker, "ac1", "public-verification-ac1-synthesis", optional=False) == 1
        assert _count(worker, "ac1", "public-verification-ac1-investigation", optional=True) == 0
        assert _count(worker, "ac2", "public-verification-ac1-investigation") == 1
        assert _count(worker, "ac2", "public-verification-review-ac1-synthesis") == 1
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())
