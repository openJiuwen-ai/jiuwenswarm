"""Review-only deadline views and cancellation cleanup on real native types."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.lh.file_artifacts import ClarificationBudgetExhausted, FileArtifacts
from jiuwenswarm.lh.plugins.native import NativeClarification, PublicRepairCap
from jiuwenswarm.lh.plugins.native_checkpoint import NativeStageRunner
from jiuwenswarm.lh.ports import PlanningWindow
from jiuwenswarm.lh.public_review import PlanningWindowElapsed
from jiuwenswarm.long_horizon.clarification.budget import SideCallBudgetExhausted
from jiuwenswarm.long_horizon.pact.long_horizon_evidence import BenchSideCallAdmission
from jiuwenswarm.long_horizon.worker import WorkerExecutionError, WorkerResult
from jiuwenswarm.pact_core.benchmark.budget import BenchBudget
from jiuwenswarm.pact_core.benchmark.types import BenchConfig

OWNER = "clarification_ratio_default"


class _Stopped(Exception):
    pass


def _budget(tmp_path: Path, *, limit: int = 1) -> BenchBudget:
    return BenchBudget(
        tmp_path / "budget",
        BenchConfig(task_id="review-bound", trial_id="t", budget_seconds=600, max_role_calls=limit),
        "work",
    )


def _file_admission(budget: BenchBudget, tmp_path: Path, deadline: float):
    return FileArtifacts().make_admission(
        budget,
        deadline=deadline,
        workdir=tmp_path,
        adapter_id="file",
        stop_requested=lambda: False,
    )


def _native_admission(budget: BenchBudget, tmp_path: Path, deadline: float):
    return BenchSideCallAdmission(
        budget,
        deadline=deadline,
        workdir=tmp_path,
        adapter_id="native",
        stop_requested=lambda: False,
    )


@pytest.mark.parametrize(
    ("make", "exhausted"),
    [
        pytest.param(_file_admission, ClarificationBudgetExhausted, id="file"),
        pytest.param(_native_admission, SideCallBudgetExhausted, id="native"),
    ],
)
def test_deadline_view_shares_owner_refusal_and_accounting(tmp_path, make, exhausted):
    budget = _budget(tmp_path)
    deadline = time.time() + 60
    owner = make(budget, tmp_path, deadline)
    review = owner.with_deadline(deadline + 60)
    assert review is not owner
    assert (review.deadline if hasattr(review, "deadline") else review._deadline) == deadline + 60
    ticket = review.admit("first")
    review.finish(ticket, status="completed")
    with pytest.raises(exhausted):
        review.admit("second")
    assert review.refused == owner.refused == "role_budget_exhausted"
    assert owner.admitted == ["first"]
    assert budget.snapshot()["role_calls"] == 1


def test_public_repair_cap_deadline_view_keeps_capped_and_forwarding(tmp_path):
    budget = _budget(tmp_path)
    inner = _native_admission(budget, tmp_path, time.time() + 60)
    owner = PublicRepairCap(inner, SideCallBudgetExhausted, attempts=3)
    first = "requirement-clarification-public-verification:ac1:attempt-4"
    second = "requirement-clarification-public-verification:ac2:attempt-4"
    with pytest.raises(SideCallBudgetExhausted):
        owner.admit(first)
    review = owner.with_deadline(time.time() + 120)
    assert isinstance(review, PublicRepairCap)
    assert review.capped is owner.capped
    assert review.refused is None
    with pytest.raises(SideCallBudgetExhausted):
        review.admit(second)
    assert owner.capped == [first, second]
    ticket = review.admit("ordinary")
    review.finish(ticket, status="completed")
    with pytest.raises(SideCallBudgetExhausted):
        review.admit("ordinary-2")
    assert review.refused == owner.refused == "role_budget_exhausted"
    assert inner.admitted == ["ordinary"]
    assert budget.snapshot()["role_calls"] == 1


def test_public_repair_cap_keeps_legacy_path_without_a_deadline_view():
    class NoView:
        refused = None

        def admit(self, stage):
            return object()

    assert PublicRepairCap(NoView(), SideCallBudgetExhausted, attempts=3).with_deadline(1.0) is None


def _production_runner(tmp_path: Path, plugin: NativeClarification, *, factory=None):
    runner = object.__new__(NativeStageRunner)
    runner.context = SimpleNamespace(session_dir=tmp_path / "session")
    runner.checkpoint = SimpleNamespace(binding="binding")
    runner.review_window = None
    runner.review_ceiling = None
    runner.public_calls = None
    runner.public_runner_factory = factory
    runner.register_calls = plugin._register_planning_calls
    return runner


def test_planning_call_registry_separates_ordinary_and_review_managers(tmp_path: Path):
    from jiuwenswarm.lh.planning_calls import PlanningCalls

    session = tmp_path / "session"
    plugin = object.__new__(NativeClarification)
    plugin._planning_call_managers = {}
    normal_key = (str(session.absolute()), "binding")
    ordinary = PlanningCalls(session, "binding", 100.0)
    plugin._register_planning_calls(session, "binding", ordinary)
    # Ordinary managers keep their first-writer semantics.
    plugin._register_planning_calls(session, "binding", PlanningCalls(session, "binding", 150.0))
    assert plugin._planning_call_managers == {normal_key: ordinary}

    review_factory = object()
    runner = _production_runner(tmp_path, plugin, factory=object())
    restore = runner.configure_review(
        _window(soft=100.0, ceiling=200.0), runner_factory=lambda: review_factory
    )
    review_key = (*normal_key, "public-review:200.0")
    assert plugin._planning_call_managers[review_key] is runner.public_calls
    assert plugin._planning_call_managers[normal_key] is ordinary
    assert runner.public_runner_factory is not None

    # The invocation scope restores the pre-review state and removes only its
    # own live registry binding.
    restore()
    assert review_key not in plugin._planning_call_managers
    assert runner.review_window is None and runner.public_calls is None
    assert plugin._planning_call_managers[normal_key] is ordinary

    # A repeated invocation replaces its manager instead of keeping a stale
    # first registration on the same lane.
    later = runner.configure_review(
        _window(soft=100.0, ceiling=200.0), runner_factory=lambda: review_factory
    )
    assert plugin._planning_call_managers[review_key] is runner.public_calls
    later()
    assert review_key not in plugin._planning_call_managers


@pytest.mark.asyncio
async def test_control_planning_call_finds_the_scoped_public_manager(tmp_path: Path):
    from jiuwenswarm.lh.planning_calls import PlanningCalls

    plugin = object.__new__(NativeClarification)
    plugin._planning_call_managers = {}
    runner = _production_runner(tmp_path, plugin, factory=object())
    restore = runner.configure_review(_window(soft=100.0, ceiling=200.0))
    manager = runner.public_calls
    assert isinstance(manager, PlanningCalls)

    async def invoke():
        await asyncio.Event().wait()

    run = asyncio.create_task(manager.run("public-criterion", "key", invoke, guard=lambda: None))
    for _ in range(20):
        if manager.active:
            break
        await asyncio.sleep(0)
    call_id = next(iter(manager.active))

    paused = await plugin.control_planning_call(
        {
            "binding": "binding",
            "deadline_unix": manager.deadline,
            "call_id": call_id,
            "action": "pause",
        }
    )
    assert paused["state"] == "paused_joined"
    resumed = await plugin.control_planning_call(
        {
            "binding": "binding",
            "deadline_unix": manager.deadline,
            "call_id": call_id,
            "action": "resume",
        }
    )
    assert resumed["state"] == "explicit_resume_submitted"

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    restore()
    assert all(entry.binding != "binding" or call_id not in entry.active for entry in plugin._planning_call_managers.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["return", "error", "cancel"])
async def test_generate_restores_the_review_scope_on_every_exit(tmp_path: Path, outcome: str):
    plugin = object.__new__(NativeClarification)
    plugin._planning_call_managers = {}
    original_factory = object()
    review_factory = object()
    runner = _production_runner(tmp_path, plugin, factory=original_factory)
    runner._public_review_depth = 0
    runner.configure_review(
        _window(soft=100.0, ceiling=200.0), runner_factory=lambda: review_factory
    )
    review_key = (
        str((tmp_path / "session").absolute()),
        "binding",
        "public-review:200.0",
    )
    assert review_key in plugin._planning_call_managers
    runner.public_review_progress_validated = True
    runner.public_review_baseline = {"ac1"}

    if outcome == "return":
        async def body(prompt, *, acceptance_criteria):
            return "value", {}

        runner._generate_public_verification = body
        assert await runner.generate_public_verification("prompt", acceptance_criteria=()) == (
            "value",
            {},
        )
    elif outcome == "error":
        failure = RuntimeError("review failed")

        async def body(prompt, *, acceptance_criteria):
            raise failure

        runner._generate_public_verification = body
        with pytest.raises(RuntimeError) as raised:
            await runner.generate_public_verification("prompt", acceptance_criteria=())
        assert raised.value is failure
    else:
        started = asyncio.Event()

        async def body(prompt, *, acceptance_criteria):
            started.set()
            await asyncio.sleep(10)

        runner._generate_public_verification = body
        task = asyncio.create_task(
            runner.generate_public_verification("prompt", acceptance_criteria=())
        )
        await asyncio.wait_for(started.wait(), timeout=1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert runner.review_window is None and runner.review_ceiling is None
    assert runner.public_calls is None
    assert runner.public_runner_factory is original_factory
    assert review_key not in plugin._planning_call_managers
    assert runner.public_review_progress_validated is False
    assert runner.public_review_baseline is None


def _watchdog_plugin() -> NativeClarification:
    plugin = object.__new__(NativeClarification)
    plugin._side_context = {"abort": threading.Event()}
    plugin.artifacts = SimpleNamespace(stopped=_Stopped)
    return plugin


def _window(*, soft: float, ceiling: float, slice_seconds: float = 0.5) -> PlanningWindow:
    return PlanningWindow(
        owner=OWNER,
        soft_deadline=soft,
        ceiling=ceiling,
        slice_seconds=slice_seconds,
    )


class _BoundaryRunner:
    """A cooperative native child that owns cleanup across cancellation rounds."""

    def __init__(self, *, mark_progress: bool = False, failure: BaseException | None = None):
        self.progress: set[str] = set()
        self.mark_progress = mark_progress
        self.failure = failure
        self.cleanup_started = asyncio.Event()
        self.second_cancel = asyncio.Event()
        self.release = asyncio.Event()

    def public_review_progress(self, prompt, criteria, *, validated=False):
        return tuple(self.progress)

    async def generate_public_verification(self, prompt, *, acceptance_criteria):
        if self.mark_progress:
            self.progress.add("c1")
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            self.cleanup_started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                # The later caller cancellation is forwarded during the join;
                # finish the cleanup-owned wait before applying the outcome.
                self.second_cancel.set()
                await self.release.wait()
            if self.failure is not None:
                raise self.failure
            return "late", {}


@pytest.mark.asyncio
async def test_outer_cancellation_during_child_cleanup_is_preserved(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )
    cleanup_started = asyncio.Event()
    cleanup_release = asyncio.Event()
    cleaned = False

    class Runner:
        def public_review_progress(self, prompt, criteria, *, validated=False):
            return ()

        async def generate_public_verification(self, prompt, *, acceptance_criteria):
            nonlocal cleaned
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cleanup_started.set()
                try:
                    await cleanup_release.wait()
                except asyncio.CancelledError:
                    # The later caller cancellation is forwarded; keep the
                    # cleanup-owned work alive until the test releases it.
                    await cleanup_release.wait()
                cleaned = True
                raise

    started = time.time()
    task = asyncio.create_task(
        _watchdog_plugin()._watch_public_review(
            Runner(),
            "prompt",
            (),
            window=_window(soft=started + 0.05, ceiling=started + 1.0),
            clock=time.time,
        )
    )
    await asyncio.wait_for(cleanup_started.wait(), timeout=1.0)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    cleanup_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["progress", "no_progress"])
@pytest.mark.parametrize("outcome", ["return", "error"])
async def test_outer_cancel_during_boundary_cleanup_wins(monkeypatch, boundary, outcome):
    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )
    failure = RuntimeError("ordinary cleanup failure") if outcome == "error" else None
    runner = _BoundaryRunner(mark_progress=boundary == "progress", failure=failure)
    started = time.time()
    task = asyncio.create_task(
        _watchdog_plugin()._watch_public_review(
            runner,
            "prompt",
            (),
            window=_window(
                soft=started + 0.05,
                ceiling=started + 1.0,
                slice_seconds=0.0 if boundary == "progress" else 0.5,
            ),
            clock=time.time,
        )
    )
    await asyncio.wait_for(runner.cleanup_started.wait(), timeout=1.0)
    task.cancel()
    try:
        await asyncio.wait_for(runner.second_cancel.wait(), timeout=1.0)
    finally:
        runner.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["progress", "no_progress"])
async def test_boundary_cleanup_preserves_a_genuine_integrity_failure(monkeypatch, boundary):
    from jiuwenswarm.lh.side_calls import SideCallIntegrityError

    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )
    failure = SideCallIntegrityError("frozen view changed")
    runner = _BoundaryRunner(mark_progress=boundary == "progress", failure=failure)
    started = time.time()
    task = asyncio.create_task(
        _watchdog_plugin()._watch_public_review(
            runner,
            "prompt",
            (),
            window=_window(
                soft=started + 0.05,
                ceiling=started + 1.0,
                slice_seconds=0.0 if boundary == "progress" else 0.5,
            ),
            clock=time.time,
        )
    )
    await asyncio.wait_for(runner.cleanup_started.wait(), timeout=1.0)
    task.cancel()
    try:
        await asyncio.wait_for(runner.second_cancel.wait(), timeout=1.0)
    finally:
        runner.release.set()
    with pytest.raises(SideCallIntegrityError) as raised:
        await asyncio.wait_for(task, timeout=1.0)
    assert raised.value is failure


@pytest.mark.asyncio
async def test_cancel_and_join_forwards_a_second_caller_cancel(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )
    first_cancel = asyncio.Event()
    second_cancel = asyncio.Event()

    class Runner:
        def public_review_progress(self, prompt, criteria, *, validated=False):
            return ()

        async def generate_public_verification(self, prompt, *, acceptance_criteria):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                first_cancel.set()
                try:
                    # Hold until the later caller cancellation is forwarded.
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    second_cancel.set()
                    raise

    started = time.time()
    task = asyncio.create_task(
        _watchdog_plugin()._watch_public_review(
            Runner(),
            "prompt",
            (),
            window=_window(soft=started + 0.05, ceiling=started + 1.0),
            clock=time.time,
        )
    )
    await asyncio.wait_for(first_cancel.wait(), timeout=1.0)
    task.cancel()
    try:
        await asyncio.wait_for(second_cancel.wait(), timeout=1.0)
    finally:
        if not task.done():
            task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)


@pytest.mark.asyncio
async def test_boundary_cancel_keeps_cleanup_work_without_a_caller_cancel(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )
    cleaned = tmp_path / "cleanup-owned.txt"

    class Runner:
        def public_review_progress(self, prompt, criteria, *, validated=False):
            return ()

        async def generate_public_verification(self, prompt, *, acceptance_criteria):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                # The normal boundary sends one cancellation only; this await
                # must be allowed to finish the cleanup-owned write.
                await asyncio.sleep(0)
                cleaned.write_text("durable cleanup", encoding="utf-8")
                return "late", {"ok": True}

    started = time.time()
    result = await _watchdog_plugin()._watch_public_review(
        Runner(),
        "prompt",
        (),
        window=_window(soft=started + 0.05, ceiling=started + 1.0),
        clock=time.time,
    )
    assert result == ("late", {"ok": True})
    assert cleaned.read_text(encoding="utf-8") == "durable cleanup"


@pytest.mark.asyncio
async def test_watchdog_keeps_a_child_result_that_wins_the_cancel_race(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )

    class Runner:
        def public_review_progress(self, prompt, criteria, *, validated=False):
            return ()

        async def generate_public_verification(self, prompt, *, acceptance_criteria):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                return "late", {"ok": True}

    started = time.time()
    result = await _watchdog_plugin()._watch_public_review(
        Runner(),
        "prompt",
        (),
        window=_window(soft=started + 0.05, ceiling=started + 1.0),
        clock=time.time,
    )
    assert result == ("late", {"ok": True})


def _stage_runner(tmp_path: Path, *, now: float, soft: float, ceiling: float):
    runner = object.__new__(NativeStageRunner)
    runner.clock = lambda: now
    runner.context = SimpleNamespace(deadline=soft)
    runner.review_window = None
    runner.review_ceiling = ceiling
    runner._public_review_depth = 1
    runner.public_review_progress_validated = False
    runner.public_review_baseline = None
    runner.public_review_completed = set()
    runner.checkpoint = SimpleNamespace(binding="binding")
    runner.exhausted = _Stopped
    runner.guard = lambda: None
    return runner


class _Criterion:
    def __init__(self, criterion_id: str) -> None:
        self.id = criterion_id

    def model_dump(self, *, mode: str) -> dict[str, str]:
        return {"id": self.id, "text": "synthetic"}


def _transport_failure(tmp_path: Path, *, usage=None) -> WorkerExecutionError:
    return WorkerExecutionError(
        "transport",
        code="NATIVE_FAILED",
        output_dir=tmp_path,
        result=WorkerResult(
            final_text="",
            events=[],
            session_id="s",
            usage=usage or {},
            status="failed",
            exit_code=1,
        ),
    )


@pytest.mark.asyncio
async def test_transport_retry_before_validated_progress_keeps_the_soft_bound(
    tmp_path, monkeypatch
):
    import jiuwenswarm.lh.plugins.native_checkpoint as checkpoint_module

    proof = {"reason": "transport_idle_stream", "failed_request_id": "r1"}
    monkeypatch.setattr(checkpoint_module, "_public_stream_failure", lambda *args: proof)
    child = SimpleNamespace(output_dir=tmp_path / "child")
    child.output_dir.mkdir()
    calls: list[int] = []
    failures: list[WorkerExecutionError] = []
    outcomes = ["fail", "fail", "ok"]

    async def generate(prompt, *, acceptance_criteria):
        calls.append(len(calls) + 1)
        if outcomes[len(calls) - 1] == "fail":
            failure = _transport_failure(
                tmp_path,
                usage={"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
            )
            failures.append(failure)
            raise failure
        return SimpleNamespace(), {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30}

    child.generate_public_verification = generate
    now = 1050.0
    runner = _stage_runner(tmp_path, now=now, soft=1000.0, ceiling=1200.0)
    criteria = (_Criterion("ac1"), _Criterion("ac2"))
    durable = {"ac1"}  # already completed before this invocation

    def validated(prompt, full, criterion):
        return criterion.id in durable

    runner._validated_public_checkpoint = validated

    # Cached-only: a real durable criterion exists at entry, but reading the
    # baseline is not new progress, so the soft bound still applies.
    assert runner.public_review_progress("prompt", criteria, validated=True) == ("ac1",)
    assert runner.public_review_progress_validated is False

    with pytest.raises(WorkerExecutionError) as rejected:
        await runner.public_invoke("prompt", criteria[0], {}, child)
    assert rejected.value is failures[0]
    assert rejected.value.public_transport_stop.reason == "public_transport_retry_no_time"
    assert calls == [1]
    assert not list(child.output_dir.glob("public-transport-retry-*.json"))

    # A later durable criterion strictly extends the baseline and unlocks the
    # review ceiling for this invocation's retry.
    durable.add("ac2")
    assert runner.public_review_progress("prompt", criteria, validated=True) == ("ac1", "ac2")
    assert runner.public_review_progress_validated is True

    async def no_sleep(seconds):
        assert seconds >= 0

    monkeypatch.setattr(checkpoint_module.asyncio, "sleep", no_sleep)
    value, usage = await runner.public_invoke("prompt", criteria[1], {}, child)
    assert value is not None
    assert usage == {"input_tokens": 11, "output_tokens": 22, "total_tokens": 33}
    assert calls == [1, 2, 3]

    receipts = list(child.output_dir.glob("public-transport-retry-*.json"))
    assert len(receipts) == 1
    receipt = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert receipt["status"] == "completed"
    assert receipt["retry_number"] == 1
    assert receipt["criterion_id"] == "ac2"
    assert receipt["usage_totals"] == {
        "input_tokens": 11,
        "output_tokens": 22,
        "total_tokens": 33,
    }
