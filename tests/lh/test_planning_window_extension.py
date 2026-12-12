# Copyright (c) 2026 Chrys. All rights reserved.

"""Narrow hosted-suite continuation for a productive implicit planning slice."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.lh.cli import arguments_from_namespace, build_parser
from jiuwenswarm.lh.controller import BenchmarkArguments, LongHorizonBenchmark
from jiuwenswarm.lh.planning_checkpoint import PlanningCheckpoint, PlanningCheckpointError
from jiuwenswarm.lh.plugins.native import NativeClarification
from jiuwenswarm.lh.plugins.native_checkpoint import NativeStageRunner
from jiuwenswarm.lh.ports import ClarificationContext, PlanningWindow
from jiuwenswarm.lh.public_review import PlanningWindowElapsed, PublicReviewProgress
from jiuwenswarm.lh.run_json import parse_lh_arguments

OWNER = "clarification_ratio_default"


class _Stopped(Exception):
    pass


class _Boom(Exception):
    pass


def _args(tmp_path: Path, **overrides: object) -> BenchmarkArguments:
    values = {
        "task": tmp_path / "task.md",
        "workdir": tmp_path,
        "output": tmp_path / "out",
        "task_id": "trial",
        "trial_id": "1",
        "budget_seconds": 1000.0,
        "budget_started_at_unix": 1000.0,
        "hosted_run_json": True,
    }
    values.update(overrides)
    return BenchmarkArguments(**values)


def _controller(tmp_path: Path, *, tree: str = "candidate", **overrides: object) -> LongHorizonBenchmark:
    controller = object.__new__(LongHorizonBenchmark)
    args = _args(tmp_path, **overrides)
    controller._args = args
    controller._phase_policy = None
    controller._abort = threading.Event()
    controller._finish_deadline = args.finish_deadline_unix
    controller._original_deadline = args.original_deadline_unix
    controller._soft_deadline = args.soft_deadline_unix
    controller._invocation = SimpleNamespace(failure=None)
    controller._plugin = SimpleNamespace(
        requires_complete_public_review=True,
        spec=SimpleNamespace(id="native"),
    )
    controller._stages = lambda state: {
        "s0": {"candidate_tree": "s0-tree", "candidate_checkpoint": "s0-cp"},
        "p0": {"candidate_tree": tree, "candidate_checkpoint": "candidate-cp"},
    }
    controller._progress = lambda state: {
        "p0": {"status": "completed", "executed": True, "stopped": None}
    }
    controller._phase = lambda state: "p0_saved"
    return controller


def _state(tree: str = "candidate") -> SimpleNamespace:
    return SimpleNamespace(
        candidate=SimpleNamespace(tree=tree, checkpoint="candidate-cp"),
        advisory={},
    )


def _budget(
    now: float,
    started: float = 1000.0,
    deadline: float | None = None,
    purpose: float | str | None = None,
) -> SimpleNamespace:
    snapshot = {"started_at": started}
    if deadline is not None:
        snapshot["deadline"] = deadline
    return SimpleNamespace(
        snapshot=lambda: snapshot,
        clock=lambda: now,
        purpose_deadline=lambda window, _purpose: (
            float(window.execution_deadline) if purpose is None else purpose
        ),
    )


def _window(deadline: float = 2000.0, execution_deadline: float | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        execution_deadline=deadline if execution_deadline is None else execution_deadline,
        deadline=deadline,
    )


def _planning_window(*, soft: float, ceiling: float, slice_seconds: float = 0.5) -> PlanningWindow:
    return PlanningWindow(
        owner=OWNER,
        soft_deadline=soft,
        ceiling=ceiling,
        slice_seconds=slice_seconds,
    )


def test_parse_provenance_records_actual_argv_presence() -> None:
    implicit = parse_lh_arguments([])
    assert implicit.hosted_run_json is False
    assert implicit.clarification_budget_ratio == 0.20
    assert implicit.clarification_budget_ratio_explicit is False

    explicit = [
        ["--clarification-budget-ratio", "0.20"],
        ["--clarification-budget-ratio=0.20"],
        ["--clarification-budget-rat", "0.2"],
    ]
    for argv in explicit:
        options = parse_lh_arguments(argv)
        assert options.hosted_run_json is False
        assert options.clarification_budget_ratio_explicit is True


def test_unhosted_cli_keeps_default_provenance(tmp_path: Path) -> None:
    options = build_parser().parse_args(["--clarification-budget-ratio", "0.2"])
    args = arguments_from_namespace(options)
    assert args.hosted_run_json is False
    assert args.clarification_budget_ratio_explicit is False


def test_deadline_owner_uses_the_stricter_tied_source(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    budget = SimpleNamespace(purpose_deadline=lambda window, purpose: 1300.0)
    window = _window()
    allowance = {"available": True, "deadline": 1300.0}
    assert controller._clarification_deadline(budget, window, allowance) == (
        1300.0,
        "clarification_purpose",
    )

    controller._args = _args(tmp_path, clarification_budget_ratio_explicit=True)
    assert controller._clarification_deadline(budget, window, allowance) == (
        1300.0,
        "clarification_ratio_explicit",
    )

    controller._args = _args(tmp_path)
    allowance = {"available": True, "deadline": 1250.0}
    assert controller._clarification_deadline(budget, window, allowance) == (
        1250.0,
        "clarification_ratio_default",
    )


def test_window_ceiling_never_exceeds_any_original_bound(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    state = _state()
    window = _window(deadline=2000.0)

    # The purpose bound equals the soft slice, so the later half-budget anchor
    # (1500) must not be used to extend the review past that purpose bound.
    assert (
        controller._public_review_window(
            state,
            _budget(now=1100.0, purpose=1300.0),
            window,
            soft_deadline=1300.0,
            owner=OWNER,
        )
        is None
    )

    # A tighter purpose above the slice but below the half-budget anchor caps
    # the extension instead of letting the anchor win.
    purpose_capped = controller._public_review_window(
        state,
        _budget(now=1100.0, purpose=1400.0),
        window,
        soft_deadline=1300.0,
        owner=OWNER,
    )
    assert purpose_capped is not None and purpose_capped.ceiling == 1400.0

    # The ratio may set the soft slice earlier than the purpose bound; the
    # later purpose bound still caps the extension before the half-budget
    # anchor, so the review cannot run to 1500.
    later_purpose = controller._public_review_window(
        state,
        _budget(now=1050.0, purpose=1300.0),
        window,
        soft_deadline=1100.0,
        owner=OWNER,
    )
    assert later_purpose is not None and later_purpose.ceiling == 1300.0

    budget = _budget(now=1100.0, purpose=1600.0)
    planning = controller._public_review_window(
        state, budget, window, soft_deadline=1300.0, owner=OWNER
    )
    assert planning is not None
    assert planning == PlanningWindow(
        owner=OWNER, soft_deadline=1300.0, ceiling=1500.0, slice_seconds=200.0
    )

    # The half-budget anchor is anchored on the original start, never on "now".
    later = controller._public_review_window(
        state, _budget(now=1200.0, purpose=1600.0), window, soft_deadline=1300.0, owner=OWNER
    )
    assert later is not None and later.ceiling == 1500.0

    tight_window = _window(deadline=1450.0, execution_deadline=1400.0)
    tightened = controller._public_review_window(
        state, budget, tight_window, soft_deadline=1300.0, owner=OWNER
    )
    assert tightened is not None and tightened.ceiling == 1400.0

    controller._finish_deadline = 1400.0
    finished = controller._public_review_window(
        state, budget, window, soft_deadline=1300.0, owner=OWNER
    )
    assert finished is not None and finished.ceiling == 1400.0

    controller._finish_deadline = controller._args.finish_deadline_unix
    controller._original_deadline = 1350.0
    hard = controller._public_review_window(
        state, budget, window, soft_deadline=1300.0, owner=OWNER
    )
    assert hard is not None and hard.ceiling == 1350.0

    durable = controller._public_review_window(
        state, _budget(now=1100.0, deadline=1250.0), window, soft_deadline=1300.0, owner=OWNER
    )
    assert durable is None

    # A pre-existing soft bound at or below the clarification slice cannot grow.
    controller._original_deadline = 2000.0
    controller._soft_deadline = 1290.0
    assert (
        controller._public_review_window(
            state, budget, window, soft_deadline=1300.0, owner=OWNER
        )
        is None
    )


@pytest.mark.parametrize("purpose", [float("nan"), float("inf"), "not-a-clock"])
def test_window_withholds_extension_for_a_nonfinite_purpose(
    tmp_path: Path, purpose: float | str
) -> None:
    controller = _controller(tmp_path)
    assert (
        controller._public_review_window(
            _state(),
            _budget(now=1100.0, purpose=purpose),
            _window(deadline=2000.0),
            soft_deadline=1300.0,
            owner=OWNER,
        )
        is None
    )


def test_window_requires_a_finite_slice(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    for budget, soft in (
        (_budget(now=1100.0), float("nan")),
        (_budget(now=float("nan")), 1300.0),
        (_budget(now=1100.0), "not-a-clock"),
    ):
        assert (
            controller._public_review_window(
                _state(), budget, _window(deadline=2000.0), soft_deadline=soft, owner=OWNER
            )
            is None
        )


def test_window_ceiling_preserves_an_explicit_finish_reserve(tmp_path: Path) -> None:
    # An explicit 90-second reserve larger than half of this short trial is the
    # tightest pre-existing bound; the old draft left only the 80-second
    # half-budget share instead of the configured 90 seconds.
    controller = _controller(
        tmp_path,
        budget_seconds=160.0,
        finish_reserve_override_seconds=90.0,
    )
    window = _window(deadline=1160.0)
    planning = controller._public_review_window(
        _state(), _budget(now=1000.0), window, soft_deadline=1050.0, owner=OWNER
    )
    assert planning is not None
    assert planning.ceiling == 1070.0
    assert window.deadline - planning.ceiling == controller._args.finish_reserve_seconds == 90.0


def test_window_requires_a_nonempty_s0_candidate_tree(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    budget = _budget(now=1100.0)
    for s0 in ({}, {"candidate_tree": None}, {"candidate_tree": ""}):
        controller._stages = lambda state, s0=s0: {
            "s0": s0,
            "p0": {"candidate_tree": "candidate", "candidate_checkpoint": "candidate-cp"},
        }
        assert (
            controller._public_review_window(
                _state(), budget, _window(), soft_deadline=1300.0, owner=OWNER
            )
            is None
        )


@pytest.mark.parametrize(
    "override",
    [
        {"hosted_run_json": False},
        {"control_profile": "bounded", "verify_command": "true"},
        {"workflow": "benchmark"},
        {"clarification_budget_ratio_explicit": True},
        {"cutoff_at_unix": 1200.0},
        {"external_live_workdir": Path("/tmp/external")},
    ],
)
def test_window_negative_controls(tmp_path: Path, override: dict[str, object]) -> None:
    controller = _controller(tmp_path, **override)
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), _window(), soft_deadline=1300.0, owner=OWNER
        )
        is None
    )


def test_window_opt_out_paths(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), _window(), soft_deadline=1300.0,
            owner="clarification_ratio_explicit",
        )
        is None
    )
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), _window(), soft_deadline=1300.0,
            owner="clarification_purpose",
        )
        is None
    )
    assert (
        controller._public_review_window(
            _state(tree="s0-tree"), _budget(now=1100.0), _window(), soft_deadline=1300.0, owner=OWNER
        )
        is None
    )
    controller._plugin.requires_complete_public_review = False
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), _window(), soft_deadline=1300.0, owner=OWNER
        )
        is None
    )
    controller._plugin.requires_complete_public_review = True
    controller._invocation.failure = RuntimeError("corrupt grant")
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), _window(), soft_deadline=1300.0, owner=OWNER
        )
        is None
    )
    controller._invocation.failure = None
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), None, soft_deadline=1300.0, owner=OWNER
        )
        is None
    )
    corrupt = SimpleNamespace(deadline="not-a-clock", execution_deadline=2000.0)
    assert (
        controller._public_review_window(
            _state(), _budget(now=1100.0), corrupt, soft_deadline=1300.0, owner=OWNER
        )
        is None
    )


class _Watchdog:
    def __init__(self, *, completed: set[str] | None = None) -> None:
        self.completed = set(completed or ())
        self.validated: list[bool] = []
        self.cancelled = False
        self.release = asyncio.Event()

    def public_review_progress(self, prompt, criteria, *, validated=False):
        self.validated.append(validated)
        return tuple(sorted(self.completed))

    async def generate_public_verification(self, prompt, *, acceptance_criteria):
        return await self.run()

    async def run(self):
        return "result", {}


def _watchdog_plugin() -> NativeClarification:
    plugin = object.__new__(NativeClarification)
    plugin._side_context = {"abort": threading.Event()}
    plugin.artifacts = SimpleNamespace(stopped=_Stopped)
    return plugin


def _short_margin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.lh.plugins.native.PUBLIC_VERIFICATION_DEADLINE_MARGIN_SECONDS", 0.01
    )


@pytest.mark.asyncio
async def test_watchdog_lets_a_productive_running_review_finish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _short_margin(monkeypatch)
    runner = _Watchdog()

    async def run():
        await asyncio.sleep(0.02)
        runner.completed.add("c1")
        await asyncio.sleep(0.08)
        return "result", {"ok": True}

    runner.run = run
    started = time.time()
    result = await _watchdog_plugin()._watch_public_review(
        runner,
        "prompt",
        (),
        window=_planning_window(soft=started + 0.05, ceiling=started + 1.0),
        clock=time.time,
    )
    assert result == ("result", {"ok": True})
    assert time.time() - started >= 0.085
    assert runner.validated and all(runner.validated)


@pytest.mark.asyncio
async def test_watchdog_stops_when_the_bound_set_does_not_strictly_grow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _short_margin(monkeypatch)
    runner = _Watchdog(completed={"c1"})

    async def run():
        runner.completed.discard("c1")
        runner.completed.add("c2")  # Same count, different identity.
        await asyncio.sleep(1.0)
        return "result", {}

    runner.run = run
    started = time.time()
    with pytest.raises(PlanningWindowElapsed) as raised:
        await _watchdog_plugin()._watch_public_review(
            runner,
            "prompt",
            (),
            window=_planning_window(soft=started + 0.05, ceiling=started + 1.0),
            clock=time.time,
        )
    assert raised.value.public_review_timer_owner == OWNER
    assert time.time() - started < 0.5


@pytest.mark.asyncio
async def test_watchdog_propagates_a_real_failure_before_the_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _short_margin(monkeypatch)
    runner = _Watchdog()

    async def run():
        await asyncio.sleep(0.02)
        raise _Boom("capacity")

    runner.run = run
    started = time.time()
    with pytest.raises(_Boom):
        await _watchdog_plugin()._watch_public_review(
            runner,
            "prompt",
            (),
            window=_planning_window(soft=started + 0.05, ceiling=started + 1.0),
            clock=time.time,
        )


@pytest.mark.asyncio
async def test_watchdog_stop_wins_over_the_no_progress_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _short_margin(monkeypatch)
    plugin = _watchdog_plugin()
    runner = _Watchdog()

    async def run():
        await asyncio.sleep(1.0)
        return "result", {}

    runner.run = run
    started = time.time()

    async def request_stop():
        await asyncio.sleep(0.01)
        plugin._side_context["abort"].set()

    stopper = asyncio.create_task(request_stop())
    with pytest.raises(_Stopped):
        await plugin._watch_public_review(
            runner,
            "prompt",
            (),
            window=_planning_window(soft=started + 0.05, ceiling=started + 1.0),
            clock=time.time,
        )
    await stopper


@pytest.mark.asyncio
async def test_watchdog_reports_a_corrupt_window_as_typed_unknown() -> None:
    corrupt_windows = (
        None,
        SimpleNamespace(soft_deadline="not-a-clock", ceiling=1.0, slice_seconds=1.0),
    )
    for corrupt in corrupt_windows:
        with pytest.raises(PlanningWindowElapsed) as raised:
            await _watchdog_plugin()._watch_public_review(
                _Watchdog(),
                "prompt",
                (),
                window=corrupt,
                clock=time.time,
            )
        assert raised.value.public_review_timer_owner == "unknown"


@pytest.mark.asyncio
async def test_watchdog_outer_cancellation_is_not_a_planning_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _short_margin(monkeypatch)
    runner = _Watchdog()

    async def run():
        await asyncio.sleep(1.0)
        return "result", {}

    runner.run = run
    started = time.time()
    task = asyncio.create_task(
        _watchdog_plugin()._watch_public_review(
            runner,
            "prompt",
            (),
            window=_planning_window(soft=started + 0.05, ceiling=started + 1.0),
            clock=time.time,
        )
    )
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_stage_runner_scopes_and_restores_the_review_ceiling(tmp_path: Path) -> None:
    window = _planning_window(soft=1300.0, ceiling=1500.0, slice_seconds=200.0)
    original_factory = object()
    review_factory = object()
    runner = object.__new__(NativeStageRunner)
    runner.checkpoint = SimpleNamespace(binding="binding")
    runner.context = ClarificationContext(
        profile=None,
        snapshot=SimpleNamespace(),
        session_id="s",
        session_dir=tmp_path / "session",
        admission=None,
        deadline=1300.0,
        planning_window=window,
        clock=time.time,
    )
    runner.review_window = None
    runner.review_ceiling = None
    runner.public_calls = None
    runner.public_runner_factory = original_factory
    runner.register_calls = None
    runner._public_review_depth = 0

    assert runner.active_deadline == 1300.0
    restore = runner.configure_review(window, runner_factory=review_factory)
    assert runner.public_runner_factory is review_factory
    assert runner.public_calls is not None
    assert runner.active_deadline == 1300.0
    runner._public_review_depth = 1
    assert runner.active_deadline == 1500.0

    restore()
    assert runner.review_window is None and runner.review_ceiling is None
    assert runner.public_calls is None and runner.public_runner_factory is original_factory
    assert runner.active_deadline == 1300.0

    # A repeated invocation gets a fresh scope and restores it again.
    again = runner.configure_review(window, runner_factory=review_factory)
    assert runner.public_calls is not None and runner.public_runner_factory is review_factory
    again()
    assert runner.review_ceiling is None and runner.public_calls is None


class _Artifacts:
    exhausted = _Stopped

    def __init__(self, snapshot: SimpleNamespace) -> None:
        self.snapshot = snapshot
        self.admission_deadlines: list[float] = []

    def load_stage_snapshot(self, output, record):
        return self.snapshot

    def make_admission(self, budget, **kwargs):
        self.admission_deadlines.append(kwargs["deadline"])
        return SimpleNamespace(admitted=[], refused=None, deadline=kwargs["deadline"])

    def read_clarification_bundle(self, turn_root, *, original_task):
        return SimpleNamespace(
            document_sha256="d",
            manifest_sha256="m",
            status="completed",
            record=lambda output: {},
        )

    def evidence_checkpoint(self, **kwargs):
        return {}


def _clarify_entry(tmp_path: Path, *, fail: bool = False, **overrides: object):
    controller = _controller(tmp_path, **overrides)
    controller._args = _args(tmp_path, **overrides)
    controller._soft_deadline = 1150.0
    controller._original_deadline = 1200.0
    controller._finish_deadline = 1200.0
    controller._clarification_budget_status = lambda state, budget, window: {
        "available": True,
        "deadline": 1100.0,
    }
    controller._model_window_closed = lambda: False
    controller._model_stop_requested = lambda: False
    controller._advance = lambda runtime, state, phase, **kwargs: state
    controller._suite_preparation = {"schema": "synthetic"}
    captured: dict[str, object] = {}

    async def run_clarification(context, task_text):
        captured["context"] = context
        if fail:
            raise _Stopped("review exhausted")
        return SimpleNamespace(status="completed")

    controller._run_clarification = run_clarification
    controller._run_async = asyncio.run
    controller._save_public_review_p0 = lambda *args, **kwargs: state
    artifacts = _Artifacts(SimpleNamespace(roots=[SimpleNamespace(view_root=str(tmp_path))]))
    controller._artifacts = artifacts
    controller._invocation = SimpleNamespace(
        invocation_id="inv",
        failure=None,
        clarification_calls=[],
        stop_reason="",
    )
    turn_root = tmp_path / "turn"
    turn_root.mkdir()
    state = SimpleNamespace(
        work_id="work",
        revision=1,
        candidate=SimpleNamespace(tree="candidate", checkpoint="candidate-cp"),
        advisory={},
    )
    budget = SimpleNamespace(
        purpose_deadline=lambda window, purpose: 1500.0,
        snapshot=lambda: {"started_at": 1000.0},
        clock=lambda: 1050.0,
    )
    window = _window(deadline=1180.0)
    before = (controller._soft_deadline, window.deadline, window.execution_deadline)
    controller._clarify(
        SimpleNamespace(),
        tmp_path / "out",
        turn_root,
        SimpleNamespace(save_result=lambda *args, **kwargs: None),
        budget,
        window,
        "task",
        SimpleNamespace(fingerprint="fp", model_context=None),
        state,
    )
    return artifacts, captured["context"], controller, before, window


def test_clarify_wires_the_review_ceiling_through_the_real_entry(tmp_path: Path) -> None:
    artifacts, context, controller, before, window = _clarify_entry(tmp_path)
    assert artifacts.admission_deadlines == [1100.0]
    assert context.deadline == 1100.0
    assert context.planning_window is not None
    assert context.planning_window.ceiling == 1150.0
    assert context.planning_window.soft_deadline == 1100.0
    assert (controller._soft_deadline, window.deadline, window.execution_deadline) == before
    assert not hasattr(controller, "_planning_window")


def test_clarify_keeps_global_boundaries_on_review_failure(tmp_path: Path) -> None:
    _, _, controller, before, window = _clarify_entry(tmp_path, fail=True)
    assert (controller._soft_deadline, window.deadline, window.execution_deadline) == before
    assert not hasattr(controller, "_planning_window")


def test_clarify_keeps_an_explicit_ratio_on_the_existing_budget(tmp_path: Path) -> None:
    artifacts, context, controller, before, window = _clarify_entry(
        tmp_path, clarification_budget_ratio_explicit=True
    )
    assert artifacts.admission_deadlines == [1100.0]
    assert context.deadline == 1100.0
    assert context.planning_window is None
    assert (controller._soft_deadline, window.deadline, window.execution_deadline) == before


class _Criterion:
    def __init__(self, criterion_id: str) -> None:
        self.id = criterion_id

    def model_dump(self, *, mode: str):
        return {"id": self.id, "text": "synthetic"}


def test_progress_watchdog_rejects_a_corrupt_checkpoint(tmp_path: Path) -> None:
    checkpoint = PlanningCheckpoint(tmp_path / "session", {"synthetic": "binding"})
    criterion = _Criterion("c1")
    prompt = "synthetic public prompt"
    full = [criterion.model_dump(mode="json")]
    key = NativeStageRunner._public_key({"prompt": prompt, "ordered_criteria": full, "criterion": full[0]})
    checkpoint.save(key, {"value": {"ok": True}})

    runner = object.__new__(NativeStageRunner)
    runner.checkpoint = checkpoint
    runner.public_review_completed = set()
    # Presence is only a cheap entered-stage hint, not strict progress.
    assert runner.public_review_progress(prompt, (criterion,)) == ("c1",)
    with pytest.raises(PlanningCheckpointError):
        runner.public_review_progress(prompt, (criterion,), validated=True)

    path = checkpoint._path(key)  # noqa: SLF001 - synthetic corruption probe
    path.write_text("{}\n")
    assert runner.public_review_progress(prompt, (criterion,)) == ("c1",)
    with pytest.raises(PlanningCheckpointError):
        runner.public_review_progress(prompt, (criterion,), validated=True)


def test_progress_nonvalidated_accepts_live_completion_before_durable_hint(
    tmp_path: Path,
) -> None:
    checkpoint = PlanningCheckpoint(tmp_path / "session", {"synthetic": "binding"})
    criterion = _Criterion("c1")
    prompt = "synthetic public prompt"
    runner = object.__new__(NativeStageRunner)
    runner.checkpoint = checkpoint
    runner.public_review_completed = {"c1"}
    runner.public_review_progress_validated = False

    # The cheap diagnostic sees the in-memory completion even though no
    # durable record exists yet.
    assert runner.public_review_progress(prompt, (criterion,)) == ("c1",)
    # Strict progress still requires the durable, fully verified checkpoint.
    assert runner.public_review_progress(prompt, (criterion,), validated=True) == ()
    assert runner.public_review_progress_validated is False


def test_receipt_carries_only_a_typed_timer_owner() -> None:
    progress = PublicReviewProgress(
        started=True,
        reason="timeout_before_planning_deadline",
        timer_owner=OWNER,
    )
    assert progress.receipt()["timer_owner"] == OWNER
    malformed = PublicReviewProgress(
        started=True,
        reason="timeout_before_planning_deadline",
        timer_owner="free prose",
    )
    assert "timer_owner" not in malformed.receipt()
