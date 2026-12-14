"""Boundaries of the wait a refused, not-yet-started candidate save may take.

The wait keeps the role worktree's handle open for up to ten seconds after a
``save_candidate_before`` refusal. Three things must stay true while it does:

* it ends before the normal finish reserve of the original budget begins, so
  the refusal it ends with is torn down and reported before the hard deadline
  even when the caller chose a much smaller finish reserve;
* memory being back is not permission to save: a stop request or deadline that
  can be observed by the time the admission has run again leaves the refusal
  standing;
* a refusal that follows the wait resets only the operation its handle still
  owns.

The allowance is checked with an injected clock. A stop request is issued from
inside the cgroup read it has to coincide with, and the marker changes hands
from inside a poll, so no case depends on how threads are scheduled. The
controller cases put the trial's original start in the past instead of
sleeping: the hard deadline stays minutes away and nothing races it.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from jiuwenswarm.pact_core.artifacts import read_json, write_json_atomic
from jiuwenswarm.pact_core.benchmark.budget import BudgetWindow
from jiuwenswarm.pact_core.runtime import RuntimeStateError
from jiuwenswarm.pact_core.runtime.store import CampaignReader

from jiuwenswarm.lh import BenchmarkArguments, LongHorizonBenchmark
from jiuwenswarm.lh.checkpoint_guard import ControllerMemoryPressure, controller_memory_diagnostic
from jiuwenswarm.lh.cli import outcome_exit_code
from jiuwenswarm.lh.controller import finish_reserve_seconds
from jiuwenswarm.lh.plugins.generic import GenericPlugin
from test_save_admission_wait import (  # noqa: F401 - the fixtures are requested by name
    CLEARED_REFUSAL_RECORD,
    FIRST_POLL,
    GATE_READS,
    REFUSAL_RECORD,
    THRESHOLD,
    TRIAL_RECORD,
    SaveEntry,
    _archive_events,
    _direct,
    _scripted,
    entry,
    fast_wait,
    posix_only,
    pressure,
)
from test_unchanged_draft_retry import RETRY_SOURCE, plugin as plain_plugin, trial

DRAFT = {"src/production.py": RETRY_SOURCE}
# The operation id another owner's marker carries.
FOREIGN = "f" * 32


# -- the wait yields the normal finish reserve -------------------------------


@pytest.mark.parametrize(
    ("chosen_reserve", "window_end"),
    [(None, 880.0), (0.05, 999.95), (400.0, 600.0)],
    ids=["default-reserve", "smaller-reserve-chosen", "larger-reserve-chosen"],
)
def test_the_allowance_ends_where_the_normal_finish_reserve_begins(
    tmp_path, git_repo_factory, chosen_reserve, window_end
):
    """A 1000 s budget normally keeps its last 120 s to stop roles and publish."""
    assert finish_reserve_seconds(1000.0) == 120.0
    args = trial(tmp_path, git_repo_factory, budget_seconds=1000.0, finish_reserve_override_seconds=chosen_reserve)
    controller = LongHorizonBenchmark(args, plugin=plain_plugin([]))
    now = [500.0]
    controller._execution_thread = threading.get_ident()
    controller._budget = SimpleNamespace(clock=lambda: now[0])
    controller._original_deadline = 1000.0
    # The model window ends where the caller's own finish reserve begins.
    controller._window = BudgetWindow(0.0, window_end, window_end, 0.0)
    wait_ends = min(window_end, 880.0)

    assert controller._save_admission_allowance() == wait_ends - 500.0
    now[0] = wait_ends - 0.5
    assert controller._save_admission_allowance() == 0.5
    for later in (wait_ends, wait_ends + 60.0):
        now[0] = later
        assert controller._save_admission_allowance() == 0.0


def _late_in_the_budget(tmp_path: Path, git_repo_factory) -> BenchmarkArguments:
    """A trial two minutes before its hard deadline whose caller chose a 50 ms finish reserve.

    A 3000 s budget normally keeps its last 150 s for finishing work. The
    original start lies far enough in the past that the whole run happens
    inside that normal reserve, while the model window stays open until 50 ms
    before the hard deadline. The run takes seconds, so it never meets the
    deadline.
    """
    budget = 3000.0
    assert finish_reserve_seconds(budget) == 150.0
    return trial(
        tmp_path,
        git_repo_factory,
        max_role_calls=4,
        budget_seconds=budget,
        budget_started_at_unix=time.time() - budget + 120.0,
        finish_reserve_override_seconds=0.05,
    )


async def _run(args: BenchmarkArguments, plugin: GenericPlugin, calls: list) -> SimpleNamespace:
    outcome = await LongHorizonBenchmark(args, plugin=plugin).run()
    report = json.loads(outcome.selection.read_text())
    return SimpleNamespace(
        outcome=outcome,
        labels=[row[0] for row in calls],
        stages=report["long_horizon"]["stages"],
        export_tree=(report["export"] or {}).get("candidate", {}).get("tree"),
        waits=_archive_events(args.output / "candidate-artifacts", "save_admission_wait"),
        ended_before_the_hard_deadline=time.time() < args.original_deadline_unix,
    )


@posix_only
@pytest.mark.asyncio
async def test_a_save_refused_inside_the_normal_finish_reserve_fails_at_once(tmp_path, git_repo_factory, pressure):
    args = _late_in_the_budget(tmp_path, git_repo_factory)
    tool = pressure.tool(released_after_polls=None)
    calls: list = []

    run = await _run(args, _scripted(calls, tool=tool, pressure_on="p0", p0_writes=DRAFT), calls)

    assert run.labels == ["p0"] and tool.launches == 1 and pressure.core_saves == []
    # The refusal is the outcome, not a spent window with the frozen source as a candidate.
    assert run.outcome.internal_failure is True and run.outcome.stop_reason == "memory_pressure"
    assert outcome_exit_code(run.outcome) == 3 and run.outcome.candidate_available is False
    assert run.outcome.controller_memory_diagnostic == TRIAL_RECORD
    assert run.export_tree in (None, run.stages["s0"]["candidate_tree"])
    assert run.ended_before_the_hard_deadline
    # The time the small reserve opened up was not spent waiting.
    [wait] = run.waits
    assert wait["readmitted"] is False
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("not_waited", "no_allowance")
    assert wait["wait"]["samples"] == 0


@posix_only
@pytest.mark.asyncio
async def test_a_sealed_draft_is_still_delivered_when_a_later_save_is_refused_inside_the_finish_reserve(
    tmp_path, git_repo_factory, pressure
):
    args = _late_in_the_budget(tmp_path, git_repo_factory)
    tool = pressure.tool(released_after_polls=None)
    calls: list = []
    plugin = _scripted(
        calls, tool=tool, pressure_on="p1", p0_writes=DRAFT, later_writes={"src/later.py": "LATER = True\n"}
    )

    run = await _run(args, plugin, calls)

    assert run.labels.count("p0") == 1 and run.labels.count("p1") == 1 and tool.launches == 1
    assert run.outcome.internal_failure is True and run.outcome.stop_reason == "memory_pressure"
    assert outcome_exit_code(run.outcome) == 3 and run.outcome.candidate_available is True
    assert run.outcome.controller_memory_diagnostic == TRIAL_RECORD
    # Only the draft sealed before the refusal is exported.
    assert run.export_tree == run.stages["p0"]["candidate_tree"] != run.stages["s0"]["candidate_tree"]
    assert len(pressure.core_saves) == 1 and run.ended_before_the_hard_deadline
    [wait] = run.waits
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("not_waited", "no_allowance")


# -- a stop request the save could observe ----------------------------------


def _revocable_allowance(entry: SaveEntry) -> dict[str, bool]:
    """Give the runtime an allowance the test withdraws the way a stop request does."""
    permit = {"open": True}
    entry.runtime.save_admission_allowance = lambda: 30.0 if permit["open"] else 0.0
    return permit


@posix_only
def test_a_stop_request_inside_the_clearing_sample_keeps_the_refusal(entry, fast_wait):
    fast_wait(limit=2.0)
    permit = _revocable_allowance(entry)
    handle = entry.draft()
    entry.cgroup.pressure()
    entry.samples.after_pressure_read(FIRST_POLL, entry.cgroup.calm)
    # The next calm read is the sample that ends the wait: the stop request lands inside it.
    entry.samples.after_calm_read(1, lambda: permit.update(open=False))

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    # The memory was back, yet nothing was admitted again and Core saved nothing.
    assert entry.admissions == ["save_candidate"] and entry.core_saves == []
    [wait] = entry.waits()
    assert wait["wait"]["status"] == "cleared" and wait["wait"]["samples"] == 2
    assert wait["readmitted"] is False and wait["withheld"] == "allowance_withdrawn"
    assert read_json(entry.archive / REFUSAL_RECORD)["sha256"] == caught.value.snapshot["sha256"]
    assert not (entry.archive / CLEARED_REFUSAL_RECORD).exists()
    [refused] = _archive_events(entry.archive, "memory_pressure")
    assert refused["reset"] == "reset" and refused["operation_id"] == handle.operation_id
    assert handle._closed and not entry.marker().exists()
    current = entry.runtime.read_work(entry.initial.work_id)
    assert current.candidate == entry.initial.candidate and current.revision == entry.initial.revision


@posix_only
def test_a_stop_request_inside_the_second_admission_keeps_the_refusal(entry, fast_wait):
    fast_wait(limit=2.0)
    permit = _revocable_allowance(entry)
    handle = entry.draft()
    entry.cgroup.pressure()
    entry.samples.after_pressure_read(FIRST_POLL, entry.cgroup.calm)
    # Calm reads from here: the sample that ends the wait, then the admission
    # that runs again finds its budget and takes its deciding sample. The stop
    # request lands inside that last read.
    entry.samples.after_calm_read(1 + GATE_READS, lambda: permit.update(open=False))

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    # The admission ran again and passed, but that is not a second permission to write.
    assert entry.admissions == ["save_candidate", "save_candidate"] and entry.core_saves == []
    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    [wait] = entry.waits()
    assert wait["wait"]["status"] == "cleared" and wait["readmitted"] is True and wait["withheld"] is None
    [withdrawn] = _archive_events(entry.archive, "save_admission_withdrawn")
    assert withdrawn["operation_id"] == handle.operation_id and withdrawn["withheld"] == "allowance_withdrawn"
    # The first refusal is this save's outcome again, under its own name.
    assert read_json(entry.archive / REFUSAL_RECORD)["sha256"] == caught.value.snapshot["sha256"]
    assert not (entry.archive / CLEARED_REFUSAL_RECORD).exists()
    [refused] = _archive_events(entry.archive, "memory_pressure")
    assert refused["reset"] == "reset" and refused["operation_id"] == handle.operation_id
    assert handle._closed and not entry.marker().exists()
    assert entry.runtime.read_work(entry.initial.work_id).candidate == entry.initial.candidate


@posix_only
@pytest.mark.asyncio
async def test_a_stop_request_inside_the_last_sample_is_not_followed_by_a_save(
    tmp_path, git_repo_factory, pressure, fast_wait
):
    fast_wait(limit=10.0, poll=0.05)
    tool = pressure.tool(released_after_polls=2)
    holder: list = []

    def stop_inside_the_clearing_sample() -> None:
        # Called when the writer returns. The container stays full until its
        # leftover tool is gone, so the next calm read is the one that ends the wait.
        pressure.samples.after_calm_read(1, lambda: holder[0].request_shutdown(None))

    run = await _direct(
        tmp_path, git_repo_factory, pressure, holder=holder,
        tool=tool, pressure_on="p0", p0_writes=DRAFT, on_return=stop_inside_the_clearing_sample,
    )

    assert run.labels == ["p0"] and tool.launches == 1 and pressure.core_saves == []
    assert run.outcome.internal_failure is True and run.outcome.stop_reason == "memory_pressure"
    assert outcome_exit_code(run.outcome) == 3
    assert run.outcome.controller_memory_diagnostic == TRIAL_RECORD
    assert run.export_tree in (None, run.stages["s0"]["candidate_tree"])
    [wait] = run.waits
    assert wait["wait"]["status"] == "cleared" and wait["wait"]["last_effective_bytes"] < THRESHOLD
    assert wait["readmitted"] is False and wait["withheld"] == "allowance_withdrawn"


# -- an operation that changed hands while the save waited -------------------


def _operations(entry: SaveEntry) -> Path:
    return CampaignReader(entry.repo, entry.initial.work_id).paths.campaign_dir / "operations"


@posix_only
@pytest.mark.parametrize("memory_returns", [True, False], ids=["wait-cleared", "wait-still-refused"])
def test_a_marker_taken_over_during_the_wait_is_left_to_its_new_owner(entry, fast_wait, memory_returns):
    fast_wait(limit=0.4)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()

    def hand_over() -> None:
        operation = read_json(entry.marker())
        operation["id"] = FOREIGN
        write_json_atomic(entry.marker(), operation)
        if memory_returns:
            entry.cgroup.calm()

    entry.samples.after_pressure_read(FIRST_POLL, hand_over)

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    assert entry.admissions == ["save_candidate"] and entry.core_saves == []
    # The new owner's operation is neither archived nor declared stopped.
    assert entry.marker().exists()
    marker = read_json(entry.marker())
    assert marker["id"] == FOREIGN
    assert "reset_reason" not in marker and "executor_stopped" not in marker
    assert not (_operations(entry) / f"{FOREIGN}.json").exists()
    assert not (_operations(entry) / f"{handle.operation_id}.json").exists()
    [refused] = _archive_events(entry.archive, "memory_pressure")
    assert refused["operation_id"] == handle.operation_id and refused["reset"] == "skipped:operation_not_owned"
    [wait] = entry.waits()
    assert wait["wait"]["status"] == ("cleared" if memory_returns else "refused") and wait["readmitted"] is False
    assert wait["withheld"] == ("operation_not_owned" if memory_returns else None)
    # This handle is released all the same: the Work's locks are free, and it
    # is the new owner's marker that keeps the next operation out.
    assert handle._closed
    with pytest.raises(RuntimeStateError, match="interrupted operation requires recover"):
        entry.runtime.begin_execution(
            entry.initial.work_id, expected_revision=entry.initial.revision, context="next", draft=True
        )


@posix_only
def test_a_refusal_after_the_wait_still_disposes_of_its_own_operation(entry, fast_wait):
    fast_wait(limit=0.2)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()

    with pytest.raises(ControllerMemoryPressure):
        entry.save(handle)

    [wait] = entry.waits()
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("refused", "time_limit")
    [refused] = _archive_events(entry.archive, "memory_pressure")
    assert refused["reset"] == "reset" and refused["operation_id"] == handle.operation_id
    archived = read_json(_operations(entry) / f"{handle.operation_id}.json")
    assert archived["reset_reason"] == "memory_pressure" and archived["executor_stopped"] is True
    assert handle._closed and not entry.marker().exists()
    # Marker and locks are both gone: the Work accepts its next execution.
    following = entry.runtime.begin_execution(
        entry.initial.work_id, expected_revision=entry.initial.revision, context="next", draft=True
    )
    following.close()
