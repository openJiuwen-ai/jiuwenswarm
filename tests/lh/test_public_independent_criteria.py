# Copyright (c) 2026 Chrys. All rights reserved.

"""One criterion without a public check must not end the review of the others.

The plugin, trial budget, shared admission, native model, stage receipts,
criterion store and planning checkpoint are real. Only the native worker is
scripted, and every ordering below is fixed by its events, never by sleeping.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip(
    "jiuwenswarm",
    reason="native Jiuwen tests require the reviewed Jiuwen source on PYTHONPATH",
)

from jiuwenswarm.long_horizon.clarification import types
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.clarification.model import PublicEvidenceUnavailable

from jiuwenswarm.lh.planning_checkpoint import PlanningCheckpointError
from jiuwenswarm.lh.public_review import public_failure_metadata, public_review_failure
from test_public_criterion_lanes import (
    _two_lane_events,
    _two_lane_payload,
    criterion_prompt_id,
    plugin_for,
    scripted_worker,
    write,
)
from test_public_pending_sibling import PROMPT, Arm, _assert_joined

GENERATION = "public-verification-ac1"
REVIEW = "public-verification-review-ac1"
SHORT = {
    GENERATION + "-investigation": "generation-investigation",
    GENERATION + "-synthesis": "generation-synthesis",
    REVIEW + "-investigation": "review-investigation",
    REVIEW + "-synthesis": "review-synthesis",
}
ORDINARY = list(SHORT.values())
UNAVAILABLE_STAGE = "public-criterion-unavailable:"


def reason_for(criterion: str) -> str:
    return f"No public source states how {criterion} can be observed; free prose the scheduler must not parse."


class EventWorker:
    """Scripted native worker with named hold points, typed replies and a call log.

    Args:
        tmp_path: Directory for the launcher material of this worker.
        gaps: Criterion id to the phase whose synthesis reports ``unavailable``.
        candidates: Criterion id to the number of unread public files its
            investigation discovers (0 none, 1 a single target, 2 ambiguous).
        spent: Criteria that stay ``unavailable`` after their one supplement.
        hold: ``(criterion, stage)`` calls that wait for their release event.
        plant: Criteria whose own native store receives a foreign entry right
            before the ``unavailable`` reply.
    """

    def __init__(
        self,
        tmp_path: Path,
        *,
        gaps: dict[str, str] | None = None,
        candidates: dict[str, int] | None = None,
        spent: set[str] | None = None,
        hold: set[tuple[str, str]] | None = None,
        plant: set[str] | None = None,
    ) -> None:
        material_dir = tmp_path / "worker-material"
        material_dir.mkdir(parents=True, exist_ok=True)
        material = scripted_worker(material_dir)
        self.binary, self.config_template = material.binary, material.config_template
        self.source_commit = "scripted-independent-criteria"
        self.workspace = tmp_path
        self.names: dict[Path, str] = {}
        self.gaps = dict(gaps or {})
        self.candidates = dict(candidates or {})
        self.spent = set(spent or ())
        self.plant = set(plant or ())
        self.release = {key: asyncio.Event() for key in (hold or ())}
        self.reached = {key: asyncio.Event() for key in (hold or ())}
        self.calls: list[tuple[str, str, bool]] = []
        self.cancelled: list[tuple[str, str]] = []

    def release_all(self) -> None:
        for event in self.release.values():
            event.set()

    async def run(self, **kwargs):
        output = Path(kwargs["output_dir"])
        prompt = kwargs["prompt"]
        criterion = self.names.get(output.parent) or criterion_prompt_id(prompt)
        self.names.setdefault(output.parent, criterion)
        stage = SHORT[kwargs["stage"]]
        phase = "review" if stage.startswith("review") else "generation"
        investigation = stage.endswith("-investigation")
        supplement = "targeted evidence supplement" in prompt
        post_supplement = "<supplement-evidence" in prompt
        self.calls.append((criterion, stage, supplement))
        key = (criterion, stage)
        try:
            if key in self.release and not supplement and not post_supplement:
                self.reached[key].set()
                await self.release[key].wait()
            session = kwargs["session_id"] or "native-" + uuid4().hex
            if investigation:
                reads = ["tests/other.py"] if supplement else ["src/api.py", "tests/test_api.py"]
                visible = ["src/api.py", "tests/test_api.py"]
                if not supplement and self.gaps.get(criterion) == phase:
                    visible.extend(["tests/other.py", "src/extra.py"][: self.candidates.get(criterion, 2)])
                events = _two_lane_events(self.workspace, grep_paths=visible, read_paths=reads, session=session)
                final = "supplement notes" if supplement else "inspected public source"
            else:
                events = []
                gap = self.gaps.get(criterion) == phase and (not post_supplement or criterion in self.spent)
                if gap and criterion in self.plant:
                    (output.parent / "public-verification-checkpoints" / "foreign-identity").mkdir()
                final = json.dumps(
                    {
                        "schema": "jiuwenswarm/pact-public-verification/v1",
                        "status": "unavailable",
                        "reason": reason_for(criterion),
                        "checks": [],
                    }
                    if gap
                    else _two_lane_payload(criterion, "tests/test_api.py")
                )
            write(
                output / "metadata.json",
                {
                    "stage": kwargs["stage"],
                    "status": "completed",
                    "session_id": session,
                    "read_only": True,
                    "tool_policy": kwargs.get("tool_policy", "configured"),
                },
            )
            write(output / "terminal-result.json", {"status": "completed", "session_id": session})
            return SimpleNamespace(
                final_text=final,
                events=events,
                session_id=session,
                usage={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                status="completed",
                exit_code=0,
            )
        except asyncio.CancelledError:
            self.cancelled.append(key)
            raise


def stages(worker: EventWorker, criterion: str, *, supplement: bool = False) -> list[str]:
    return [stage for name, stage, optional in worker.calls if name == criterion and optional is supplement]


def unavailable_rows(arm: Arm) -> dict[int, dict]:
    """Durable unavailable-criterion records of this Work, by original index."""
    rows = {}
    for path in arm.runner.checkpoint.root.glob("*.json"):
        row = json.loads(path.read_text())
        if str(row.get("stage", "")).startswith(UNAVAILABLE_STAGE):
            rows[row["payload"]["criterion_index"]] = row["payload"]
    return rows


def reviewed_keys(arm: Arm, indexes) -> set[str]:
    return {arm.outer_key(index) for index in indexes}


async def reached(worker: EventWorker, *keys: tuple[str, str]) -> None:
    await asyncio.wait_for(asyncio.gather(*(worker.reached[key].wait() for key in keys)), 20)


async def reached_while_running(task: asyncio.Task, event: asyncio.Event) -> bool:
    """True when ``event`` is set before the review task returns."""
    waiter = asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait({task, waiter}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        return waiter.done() and not task.done()
    finally:
        waiter.cancel()


@asynccontextmanager
async def started(arm: Arm):
    """Run the review as a task and always join it before the test returns."""
    task = asyncio.create_task(arm.run())
    try:
        yield task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def resumed(arm: Arm) -> Arm:
    """A later invocation of the same Work: new plugin, runner and checkpoint reader."""
    arm.plugin = plugin_for(arm.worker, arm.workspace)
    arm.runner = await arm.plugin.planning_runner(arm.context, PROMPT)
    return arm


async def failed_review(arm: Arm) -> PublicEvidenceUnavailable:
    with pytest.raises(PublicEvidenceUnavailable) as raised:
        await asyncio.wait_for(arm.run(), 20)
    return raised.value


def test_unavailable_criterion_keeps_in_flight_and_queued_siblings(tmp_path, git_repo_factory):
    async def main():
        hold = {
            ("ac1", "generation-synthesis"),  # the reply that reports the gap
            ("ac2", "review-investigation"),  # checks generated, strict review admitted
            ("ac3", "generation-synthesis"),  # still generating
            ("ac4", "generation-investigation"),  # just dispatched
            ("ac5", "generation-investigation"),  # queued behind the four lanes
        }
        worker = EventWorker(tmp_path, gaps={"ac1": "generation"}, hold=hold)
        arm = await Arm(tmp_path, git_repo_factory, count=6, limit=None, worker=worker).prepare()
        async with started(arm) as task:
            await reached(
                worker,
                ("ac1", "generation-synthesis"),
                ("ac2", "review-investigation"),
                ("ac3", "generation-synthesis"),
                ("ac4", "generation-investigation"),
            )
            assert not worker.reached[("ac5", "generation-investigation")].is_set()
            worker.release[("ac1", "generation-synthesis")].set()
            # The lane that held the gap takes the next queued original while
            # the three admitted siblings are still in flight.
            assert await reached_while_running(task, worker.reached[("ac5", "generation-investigation")])
            assert worker.cancelled == []
            assert arm.runner.public_review_completed == set()
            worker.release_all()
            with pytest.raises(PublicEvidenceUnavailable) as raised:
                await asyncio.wait_for(task, 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert raised.value.reason == reason_for("ac1")
        siblings = [f"ac{index}" for index in range(2, 7)]
        assert arm.runner.public_review_completed == set(siblings)
        assert {row["stage"] for row in arm.outer_rows()} == reviewed_keys(arm, range(2, 7))
        # Every reviewed sibling proves its own origin; the gap is not progress.
        assert arm.runner.public_review_progress(PROMPT, arm.criteria, validated=True) == tuple(siblings)
        assert worker.cancelled == []
        for criterion in siblings:
            assert stages(worker, criterion) == ORDINARY
        assert stages(worker, "ac1") == ["generation-investigation", "generation-synthesis"]
        assert stages(worker, "ac1", supplement=True) == []
        snapshot = arm.budget.snapshot()
        assert [call["status"] for call in snapshot["calls"]] == ["completed"] * 22
        _assert_joined(arm, snapshot)

    asyncio.run(main())


@pytest.mark.parametrize("lanes", [1, 4])
@pytest.mark.parametrize("position", [1, 3, 5])
def test_every_other_criterion_is_reviewed_in_any_order(tmp_path, git_repo_factory, lanes, position):
    async def main():
        gap = f"ac{position}"
        worker = EventWorker(tmp_path, gaps={gap: "generation"})
        arm = await Arm(tmp_path, git_repo_factory, count=5, limit=None, worker=worker).prepare()
        arm.runner.public_concurrency = lanes
        failure = await failed_review(arm)
        others = [index for index in range(1, 6) if index != position]
        assert public_failure_metadata(failure) == ("generation", "evidence_unavailable", position)
        assert arm.runner.public_review_completed == {f"ac{index}" for index in others}
        assert {row["stage"] for row in arm.outer_rows()} == reviewed_keys(arm, others)
        assert set(unavailable_rows(arm)) == {position}
        for index in others:
            assert stages(worker, f"ac{index}") == ORDINARY
        assert worker.cancelled == []
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_several_gaps_keep_their_own_requirement_reason_and_proof(tmp_path, git_repo_factory):
    async def main():
        worker = EventWorker(
            tmp_path,
            gaps={"ac2": "generation", "ac4": "review"},
            candidates={"ac2": 2, "ac4": 0},
        )
        arm = await Arm(tmp_path, git_repo_factory, count=5, limit=None, worker=worker).prepare()
        failure = await failed_review(arm)
        # The lowest original index is the stable selection; the other
        # original failure stays attached to it.
        assert public_failure_metadata(failure) == ("generation", "evidence_unavailable", 2)
        assert failure.reason == reason_for("ac2")
        assert any("public criterion chain 4 also failed" in note for note in failure.__notes__)
        assert arm.runner.public_review_completed == {"ac1", "ac3", "ac5"}
        assert {row["stage"] for row in arm.outer_rows()} == reviewed_keys(arm, (1, 3, 5))
        rows = unavailable_rows(arm)
        assert set(rows) == {2, 4}
        snapshot = arm.snapshot
        for index, phase, stage, decision in (
            (2, "generation", GENERATION, "ambiguous_candidate"),
            (4, "review", REVIEW, "no_candidate"),
        ):
            row = rows[index]
            criterion = arm.criteria[index - 1]
            assert row["schema"] == "long-horizon/public-criterion-unavailable/v1"
            assert row["criterion"] == criterion.model_dump(mode="json")
            assert (row["phase"], row["stage"], row["stop_class"]) == (phase, stage, "evidence_unavailable")
            assert row["reason"] == reason_for(criterion.id)
            assert row["message"] == f"{stage}: {reason_for(criterion.id)}"
            assert (row["supplement_decision"], row["supplement_attempts"], row["supplement_new_files"]) == (
                decision, 0, 0,
            )
            assert (row["snapshot_id"], row["snapshot_manifest_hash"]) == (
                snapshot.snapshot_id, snapshot.manifest_hash,
            )
            root = Path(row["origin"]["native_root"])
            assert root.is_relative_to(arm.context.session_dir)
            assert worker.names[root] == criterion.id
            for reference in row["origin"]["references"]:
                path = Path(reference["path"])
                assert path.parent == root
                assert hashlib.sha256(path.read_bytes()).hexdigest() == reference["sha256"]
        statuses = {
            index: [json.loads(Path(item["path"]).read_text())["status"] for item in rows[index]["origin"]["references"]]
            for index in rows
        }
        assert statuses == {2: ["unavailable"], 4: ["completed", "unavailable"]}
        listed = arm.runner.unavailable_public_criteria(PROMPT, arm.criteria)
        assert [
            (item["criterion_index"], item["criterion_id"], item["phase"], item["reason"], item["supplement_decision"])
            for item in listed
        ] == [
            (2, "ac2", "generation", reason_for("ac2"), "ambiguous_candidate"),
            (4, "ac4", "review", reason_for("ac4"), "no_candidate"),
        ]
        assert [item["criterion"] for item in listed] == [
            arm.criteria[1].model_dump(mode="json"), arm.criteria[3].model_dump(mode="json"),
        ]
        assert worker.cancelled == []
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_spent_supplement_closes_the_gap(tmp_path, git_repo_factory):
    async def main():
        worker = EventWorker(tmp_path, gaps={"ac1": "generation"}, candidates={"ac1": 1}, spent={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=None, worker=worker).prepare()
        failure = await failed_review(arm)
        assert public_failure_metadata(failure) == ("generation", "evidence_unavailable", 1)
        # The one optional read was made and the criterion still has no check.
        assert stages(worker, "ac1", supplement=True) == ["generation-investigation"]
        row = unavailable_rows(arm)[1]
        assert (row["supplement_decision"], row["supplement_attempts"]) == ("unavailable", 1)
        receipt = json.loads(Path(row["origin"]["references"][-1]["path"]).read_text())
        assert (receipt["status"], receipt["supplement_used"]) == ("unavailable", True)
        assert arm.runner.public_review_completed == {"ac2", "ac3"}
        assert worker.cancelled == []

    asyncio.run(main())


def test_resume_reads_back_requirement_and_reason_without_a_call(tmp_path, git_repo_factory):
    async def main():
        worker = EventWorker(tmp_path, gaps={"ac3": "generation"})
        arm = await Arm(tmp_path, git_repo_factory, count=4, limit=None, worker=worker).prepare()
        first = await failed_review(arm)
        ledger = len(arm.budget.snapshot()["calls"])
        record = {
            path.name: path.read_bytes()
            for path in arm.runner.checkpoint.root.glob("*.json")
        }
        worker.calls.clear()

        await resumed(arm)
        assert arm.runner.public_review_completed == set()
        assert arm.runner.public_supplement_decision("ac3", "generation") is None
        listed = arm.runner.unavailable_public_criteria(PROMPT, arm.criteria)
        assert [(item["criterion_index"], item["reason"]) for item in listed] == [(3, reason_for("ac3"))]
        second = await failed_review(arm)
        assert second is not first
        assert public_failure_metadata(second) == public_failure_metadata(first) == (
            "generation", "evidence_unavailable", 3,
        )
        assert (second.stage, second.reason, str(second)) == (first.stage, first.reason, str(first))
        # Nothing was asked again and no role call was admitted.
        assert worker.calls == []
        assert len(arm.budget.snapshot()["calls"]) == ledger
        assert arm.runner.public_supplement_decision("ac3", "generation") == "ambiguous_candidate"
        assert arm.runner.public_review_completed == {"ac1", "ac2", "ac4"}
        assert {
            path.name: path.read_bytes()
            for path in arm.runner.checkpoint.root.glob("*.json")
        } == record
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_restated_requirement_is_reviewed_again(tmp_path, git_repo_factory):
    async def main():
        worker = EventWorker(tmp_path, gaps={"ac3": "generation"})
        arm = await Arm(tmp_path, git_repo_factory, count=4, limit=None, worker=worker).prepare()
        await failed_review(arm)
        # A new decision restates the open requirement; the public source now
        # lets the worker write its check.
        restated = types.PactAcceptanceCriterion(id="ac3", text="Criterion 3, restated with an observable result")
        arm.criteria = (*arm.criteria[:2], restated, arm.criteria[3])
        worker.gaps = {}
        worker.calls.clear()
        await resumed(arm)
        assert arm.runner.unavailable_public_criteria(PROMPT, arm.criteria) == ()
        value, _ = await asyncio.wait_for(arm.run(), 20)
        assert value.status == "ready"
        assert stages(worker, "ac3") == ORDINARY
        assert arm.runner.public_review_completed == {"ac1", "ac2", "ac3", "ac4"}

    asyncio.run(main())


def test_capacity_skipped_supplement_is_parked_but_asked_again(tmp_path, git_repo_factory):
    """A supplement the ledger could not afford leaves the requirement open."""

    async def main():
        worker = EventWorker(tmp_path, gaps={"ac2": "generation"}, candidates={"ac2": 1})
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=9, worker=worker).prepare()
        arm.runner.public_concurrency = 1
        failure = await failed_review(arm)
        assert public_failure_metadata(failure) == ("generation", "evidence_unavailable", 2)
        decision = arm.runner.public_supplement_decision("ac2", "generation")
        assert decision in {"capacity", "role_budget_exhausted"}
        assert stages(worker, "ac2", supplement=True) == []
        assert unavailable_rows(arm) == {}
        assert arm.runner.unavailable_public_criteria(PROMPT, arm.criteria) == ()
        assert arm.runner.public_review_completed == {"ac1"}

        worker.calls.clear()
        await resumed(arm)
        arm.runner.public_concurrency = 1
        again = await failed_review(arm)
        assert public_failure_metadata(again) == ("generation", "evidence_unavailable", 2)
        assert stages(worker, "ac1") == []
        assert stages(worker, "ac2") == ["generation-investigation", "generation-synthesis"]
        assert unavailable_rows(arm) == {}
        assert len(arm.budget.snapshot()["calls"]) <= 9

    asyncio.run(main())


def test_parked_criterion_does_not_block_a_siblings_supplement(tmp_path, git_repo_factory):
    """Under a finite call limit a parked criterion owes no further mandatory call."""

    async def main():
        worker = EventWorker(
            tmp_path,
            gaps={"ac1": "generation", "ac2": "generation"},
            candidates={"ac1": 2, "ac2": 1},
        )
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=24, worker=worker).prepare()
        arm.runner.public_concurrency = 1
        failure = await failed_review(arm)
        assert public_failure_metadata(failure) == ("generation", "evidence_unavailable", 1)
        # ac2 read its single target and its check was reviewed.
        assert stages(worker, "ac2", supplement=True) == ["generation-investigation"]
        assert arm.runner.public_supplement_decision("ac2", "generation") == "new_evidence"
        assert arm.runner.public_review_completed == {"ac2"}
        assert {row["stage"] for row in arm.outer_rows()} == reviewed_keys(arm, (2,))
        assert set(unavailable_rows(arm)) == {1}

    asyncio.run(main())


def failed_call_event(monkeypatch) -> asyncio.Event:
    """Set once PlanningCalls has published a public criterion call as failed."""
    from jiuwenswarm.lh.planning_calls import PlanningCalls

    original = PlanningCalls._state
    fired = asyncio.Event()

    async def state(self, call, value):
        result = await original(self, call, value)
        if value == "failed" and call.stage == "public-criterion":
            fired.set()
        return result

    monkeypatch.setattr(PlanningCalls, "_state", state)
    return fired


def test_deferred_criterion_is_not_replayed_beside_a_parked_one(tmp_path, git_repo_factory, monkeypatch):
    """The dedicated sibling-pending deferral keeps its own narrow replay rule."""

    async def main():
        hold = {("ac2", "generation-investigation"), ("ac3", "generation-investigation")}
        worker = EventWorker(
            tmp_path,
            gaps={"ac1": "generation", "ac2": "generation"},
            candidates={"ac1": 1, "ac2": 2},
            hold=hold,
        )
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=40, worker=worker).prepare()
        failed = failed_call_event(monkeypatch)
        async with started(arm) as task:
            # ac1 asks for its single target while both siblings still owe
            # mandatory calls, so its supplement is deferred, not refused.
            await asyncio.wait_for(failed.wait(), 20)
            worker.release_all()
            with pytest.raises(PublicEvidenceUnavailable) as raised:
                await asyncio.wait_for(task, 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert arm.runner.public_supplement_decision("ac1", "generation") == "sibling_criterion_pending"
        assert stages(worker, "ac1") == ["generation-investigation", "generation-synthesis"]
        assert stages(worker, "ac1", supplement=True) == []
        assert arm.runner.public_review_completed == {"ac3"}
        # Only the closed gap is durable; the deferred one stays open.
        assert set(unavailable_rows(arm)) == {2}
        assert worker.cancelled == []

        # The next invocation asks the open requirement only. Its siblings are
        # settled now, so its one supplement is admitted and it is reviewed.
        worker.calls.clear()
        await resumed(arm)
        again = await failed_review(arm)
        assert public_failure_metadata(again) == ("generation", "evidence_unavailable", 2)
        assert stages(worker, "ac1", supplement=True) == ["generation-investigation"]
        assert stages(worker, "ac2") == [] and stages(worker, "ac3") == []
        assert arm.runner.public_review_completed == {"ac1", "ac3"}

    asyncio.run(main())


def test_trial_budget_refusal_still_ends_the_review(tmp_path, git_repo_factory):
    async def main():
        hold = {("ac2", "generation-investigation"), ("ac3", "generation-investigation")}
        worker = EventWorker(tmp_path, gaps={"ac1": "generation"}, hold=hold)
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=7, worker=worker).prepare()
        arm.runner.public_concurrency = 2
        async with started(arm) as task:
            await reached(worker, ("ac2", "generation-investigation"))
            # ac1 is parked: its lane has taken the queued ac3.
            assert await reached_while_running(task, worker.reached[("ac3", "generation-investigation")])
            worker.release_all()
            with pytest.raises(SideCallBudgetExhausted) as raised:
                await asyncio.wait_for(task, 20)
        assert not isinstance(raised.value, PublicEvidenceUnavailable)
        assert public_failure_metadata(raised.value)[1] != "evidence_unavailable"
        assert arm.inner.refused
        snapshot = arm.budget.snapshot()
        assert len(snapshot["calls"]) <= 7
        assert arm.runner.public_review_completed == set()
        # The local gap found before the refusal is still on record.
        assert set(unavailable_rows(arm)) == {1}
        _assert_joined(arm, snapshot)

    asyncio.run(main())


@pytest.mark.parametrize("stop", ["abort", "cancel", "deadline"])
def test_global_stop_still_ends_the_review_and_joins(tmp_path, git_repo_factory, stop):
    async def main():
        hold = {("ac2", "generation-investigation"), ("ac3", "generation-investigation")}
        worker = EventWorker(tmp_path, gaps={"ac1": "generation"}, hold=hold)
        arm = await Arm(tmp_path, git_repo_factory, count=4, limit=None, worker=worker).prepare()
        arm.runner.public_concurrency = 2
        async with started(arm) as task:
            await reached(worker, ("ac2", "generation-investigation"))
            assert await reached_while_running(task, worker.reached[("ac3", "generation-investigation")])
            if stop == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 20)
                assert task.cancelled()
            else:
                if stop == "abort":
                    arm.runner.abort.set()
                    expected = arm.runner.stopped
                else:
                    arm.context.deadline = time.time() - 1
                    expected = arm.runner.exhausted
                worker.release_all()
                with pytest.raises(expected) as raised:
                    await asyncio.wait_for(task, 20)
                assert not isinstance(raised.value, PublicEvidenceUnavailable)
        if stop == "cancel":
            assert sorted(worker.cancelled) == sorted(hold)
        assert arm.runner.public_review_completed == set()
        assert arm.outer_rows() == []
        assert not any(name == "ac4" for name, _, _ in worker.calls)
        assert set(unavailable_rows(arm)) == {1}
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


@pytest.mark.parametrize("damage", ["receipt_changed", "receipt_missing", "record_changed"])
def test_damaged_unavailable_record_fails_closed(tmp_path, git_repo_factory, damage):
    async def main():
        worker = EventWorker(tmp_path, gaps={"ac2": "generation"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=None, worker=worker).prepare()
        await failed_review(arm)
        row = unavailable_rows(arm)[2]
        receipt = Path(row["origin"]["references"][0]["path"])
        if damage == "receipt_changed":
            receipt.write_bytes(receipt.read_bytes() + b" ")
        elif damage == "receipt_missing":
            receipt.unlink()
        else:
            path = next(
                item for item in arm.runner.checkpoint.root.glob("*.json")
                if str(json.loads(item.read_text()).get("stage", "")).startswith(UNAVAILABLE_STAGE)
            )
            stored = json.loads(path.read_text())
            stored["payload"]["reason"] = "a different reason"
            path.write_text(json.dumps(stored))
        worker.calls.clear()
        await resumed(arm)
        with pytest.raises(PlanningCheckpointError):
            arm.runner.unavailable_public_criteria(PROMPT, arm.criteria)
        with pytest.raises(PlanningCheckpointError):
            await asyncio.wait_for(arm.run(), 20)
        # Corrupt own-Work evidence is never repaired by asking again.
        assert stages(worker, "ac2") == []
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def test_unproven_unavailable_keeps_the_original_stop(tmp_path, git_repo_factory):
    """Without the criterion's own structural proof the failure is not parked."""

    async def main():
        hold = {("ac1", "generation-synthesis"), ("ac2", "generation-investigation")}
        worker = EventWorker(tmp_path, gaps={"ac1": "generation"}, hold=hold, plant={"ac1"})
        arm = await Arm(tmp_path, git_repo_factory, count=3, limit=None, worker=worker).prepare()
        arm.runner.public_concurrency = 2
        async with started(arm) as task:
            await reached(worker, ("ac1", "generation-synthesis"), ("ac2", "generation-investigation"))
            worker.release[("ac1", "generation-synthesis")].set()
            with pytest.raises(PublicEvidenceUnavailable) as raised:
                await asyncio.wait_for(task, 20)
        assert public_failure_metadata(raised.value) == ("generation", "evidence_unavailable", 1)
        assert worker.cancelled == [("ac2", "generation-investigation")]
        assert not any(name == "ac3" for name, _, _ in worker.calls)
        assert unavailable_rows(arm) == {}
        assert arm.runner.public_review_completed == set()
        _assert_joined(arm, arm.budget.snapshot())

    asyncio.run(main())


def stage_receipt(arm: Arm, root: Path, stage: str, sequence: int, status: str) -> Path:
    path = root / f"public-stage-{stage}-{sequence:04d}.json"
    write(
        path,
        {
            "schema": "jiuwenswarm/public-verification-stage/v1",
            "stage": stage,
            "status": status,
            "synthesis_tool_policy": "none",
            "snapshot_id": arm.snapshot.snapshot_id,
            "snapshot_manifest_hash": arm.snapshot.manifest_hash,
        },
    )
    return path


def test_newest_stage_receipt_is_the_one_that_binds(tmp_path, git_repo_factory):
    """A transport retry leaves an earlier receipt of the same stage in the root."""

    async def main():
        worker = EventWorker(tmp_path)
        arm = await Arm(tmp_path, git_repo_factory, count=2, limit=None, worker=worker).prepare()
        root = arm.context.session_dir / "native-attempts" / "retried"
        stage_receipt(arm, root, GENERATION, 1, "failed")
        newest = stage_receipt(arm, root, GENERATION, 7, "unavailable")
        # A sub-stage record and an unnumbered name never stand for the stage.
        stage_receipt(arm, root, GENERATION + "-investigation", 9, "unavailable")
        write(root / f"public-stage-{GENERATION}-latest.json", {"status": "unavailable"})
        receipt, reference = arm.runner._unavailable_stage_receipt(root, GENERATION, "unavailable")
        assert receipt["status"] == "unavailable"
        assert reference == {"path": str(newest), "sha256": hashlib.sha256(newest.read_bytes()).hexdigest()}

        stage_receipt(arm, root, GENERATION, 8, "failed")
        with pytest.raises(PlanningCheckpointError):
            arm.runner._unavailable_stage_receipt(root, GENERATION, "unavailable")
        with pytest.raises(PlanningCheckpointError):
            arm.runner._unavailable_stage_receipt(root, REVIEW, "unavailable")
        foreign = stage_receipt(arm, root, REVIEW, 9, "unavailable")
        stored = json.loads(foreign.read_text())
        stored["snapshot_manifest_hash"] = "0" * 64
        write(foreign, stored)
        with pytest.raises(PlanningCheckpointError):
            arm.runner._unavailable_stage_receipt(root, REVIEW, "unavailable")

    asyncio.run(main())


def test_review_entry_stays_incomplete_and_names_the_open_requirement(tmp_path, git_repo_factory):
    async def main():
        worker = EventWorker(tmp_path, gaps={"ac4": "review"})
        arm = await Arm(tmp_path, git_repo_factory, count=5, limit=None, worker=worker).prepare()
        goal = types.PactGoalContract(
            schema="pact-runtime/goal-contract/v1",
            goal=PROMPT,
            acceptance_criteria=list(arm.criteria),
            non_goals=[],
        )
        plan = types.PactInitialPlan(
            schema="pact-runtime/initial-plan/v1",
            constraints=[],
            missions=[
                {
                    "id": "m1",
                    "objective": PROMPT,
                    "target_ac_ids": [criterion.id for criterion in arm.criteria],
                    "dependencies": [],
                    "verification_intent": "Check every criterion",
                }
            ],
        )
        pair = SimpleNamespace(goal_contract=goal, initial_plan=plan)

        async def review():
            return await arm.plugin._bounded_public_verification(
                arm.runner,
                arm.context,
                arm.admission,
                SimpleNamespace(rendered=PROMPT),
                SimpleNamespace(delta=""),
                pair,
            )

        with pytest.raises(arm.plugin.artifacts.exhausted) as failure:
            await asyncio.wait_for(review(), 20)
        progress = public_review_failure(failure.value)
        assert progress is not None and progress.reason == "public_evidence_unavailable"
        assert progress.completed_criteria == ("ac1", "ac2", "ac3", "ac5")
        assert (progress.completed_count, progress.required_count) == (4, 5)
        assert (progress.phase, progress.stop_class, progress.criterion_index, progress.criterion_id) == (
            "review", "evidence_unavailable", 4, "ac4",
        )
        assert progress.supplement_decision == "ambiguous_candidate"
        assert reason_for("ac4") in progress.detail
        assert worker.cancelled == []

        # The same Work entered again: the contract is still incomplete for the
        # same requirement, and no native call is made to say so.
        worker.calls.clear()
        await resumed(arm)
        with pytest.raises(arm.plugin.artifacts.exhausted) as failure:
            await asyncio.wait_for(review(), 20)
        again = public_review_failure(failure.value)
        assert again is not None and again.reason == "public_evidence_unavailable"
        assert again.completed_criteria == progress.completed_criteria
        assert (again.phase, again.stop_class, again.criterion_index, again.criterion_id) == (
            "review", "evidence_unavailable", 4, "ac4",
        )
        assert again.supplement_decision == "ambiguous_candidate"
        assert worker.calls == []

    asyncio.run(main())
