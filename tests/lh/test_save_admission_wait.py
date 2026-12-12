"""A refused, not-yet-started candidate save may wait briefly for memory headroom.

The writer's process group is killed without confirming that its members are
gone, so memory of processes that already ended can still be charged to the
cgroup when the single ``save_candidate_before`` sample is taken. Three layers
are covered here: the bounded wait itself (injected clock, no processes), the
production save entry on a real ``WorkRuntime``, and the hosted
``run_lh_document`` path with a real leftover tool process: the stand-in
cgroup clears only after that process has really ended and the product has
looked again.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
from jiuwenswarm.pact_core.artifacts import read_json, write_json_atomic
from jiuwenswarm.pact_core.benchmark.budget import BudgetWindow
from jiuwenswarm.pact_core.runtime import WorkRuntime
from jiuwenswarm.pact_core.runtime.boundary import marker_path
from jiuwenswarm.pact_core.runtime.store import CampaignReader

from jiuwenswarm.lh import Capabilities, ExecutionBinding, LongHorizonBenchmark, cli, run_json
from jiuwenswarm.lh import checkpoint_guard, memory_guard
from jiuwenswarm.lh.checkpoint_guard import (
    CandidateTooLarge,
    ControllerMemoryPressure,
    check_controller_memory,
    controller_memory_diagnostic,
)
from jiuwenswarm.lh.cli import outcome_exit_code
from jiuwenswarm.lh.controller import _run_before_deadline
from jiuwenswarm.lh.harbor_unified import candidate_artifacts
from jiuwenswarm.lh.harbor_unified.candidate_artifacts import make_evidence_runtime
from jiuwenswarm.lh.memory_guard import memory_budget, read_memory_checkpoint
from jiuwenswarm.lh.plugins.generic import GenericPlugin
from jiuwenswarm.lh.run_json import run_lh_document
from test_run_json_host_budget import _doc, _finished, _records
from test_unchanged_draft_retry import (
    JOB_EXTRA_ARGS,
    RETRY_SOURCE,
    RetryAgent,
    call_label,
    plugin as plain_plugin,
    stop_after_retry,
    trial,
)

GIB = 1024 * 1024 * 1024
# The cgroup totals the finished trial reported at its refused save.
LIMIT = 8589934592
CURRENT = 8589881344
CLEAN_CACHE = 14319616
EFFECTIVE = 8575561728
RESERVE = 1288490188
THRESHOLD = 7301444404
CALM = 2 * GIB
REFUSAL_RECORD = "controller-memory-checkpoint.json"
CLEARED_REFUSAL_RECORD = "controller-memory-checkpoint.cleared.json"
TRIAL_RECORD = {
    "scope": "controller_checkpoint",
    "stage": "save_candidate_before",
    "usage_basis": "memory.stat",
    "limit_bytes": LIMIT,
    "current_bytes": CURRENT,
    "effective_bytes": EFFECTIVE,
    "reserve_bytes": RESERVE,
    "threshold_bytes": THRESHOLD,
}
CONTRACT = {
    "schema": "pact-runtime/goal-contract/v1",
    "goal": "Keep the draft a finished writer left in its checkout",
    "acceptance_criteria": [{"id": "draft", "text": "The draft is sealed"}],
    "non_goals": [],
}
# Usage reads the product makes before the wait polls: the gate finds its
# budget and takes the deciding sample, then the wait finds its budget.
GATE_READS = 2
WAIT_SETUP_READS = 1
FIRST_POLL = GATE_READS + WAIT_SETUP_READS + 1
posix_only = pytest.mark.skipif(os.name == "nt", reason="Core advisory locks and process groups are POSIX")


def _write(path: Path, text: str) -> None:
    """Replace a stand-in cgroup file atomically: the product polls it concurrently."""
    temporary = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
    temporary.write_text(text)
    os.replace(temporary, path)


class Cgroup:
    """A directory standing in for the task container's cgroup v2 files."""

    def __init__(self, root: Path, *, maximum: int = LIMIT) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        _write(root / "memory.max", f"{maximum}\n")
        self.calm()

    def usage(self, current: int, *, clean_cache: int = 0) -> None:
        # The counters first: a reader between the two writes sees more page
        # cache with the old total, never less usage than either state has.
        _write(self.root / "memory.stat", f"anon 0\nfile {clean_cache}\nfile_dirty 0\nfile_writeback 0\n")
        _write(self.root / "memory.current", f"{current}\n")

    def pressure(self) -> None:
        self.usage(CURRENT, clean_cache=CLEAN_CACHE)

    def calm(self) -> None:
        self.usage(CALM)


class Samples:
    """Every cgroup usage read the product makes, and the time it spent waiting."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, threshold: int) -> None:
        self.threshold = threshold
        self.rows: list[tuple[float, int | None]] = []
        self.waits: list[tuple[float, float]] = []
        self._after_pressure: dict[int, object] = {}
        self._after_calm: dict[int, object] = {}
        real = memory_guard.read_cgroup_memory_usage

        def counted(path):
            value = real(path)
            self.rows.append((time.monotonic(), value[1]))
            high = value[1] is not None and value[1] >= self.threshold
            hooks, count = (self._after_pressure, len(self.pressured())) if high else (self._after_calm, len(self.calm()))
            action = hooks.pop(count, None)
            if action is not None:
                action()
            return value

        monkeypatch.setattr(memory_guard, "read_cgroup_memory_usage", counted)
        real_wait = getattr(candidate_artifacts, "wait_for_save_admission", None)
        if real_wait is not None:

            def timed_wait(refusal, **named):
                started = time.monotonic()
                try:
                    return real_wait(refusal, **named)
                finally:
                    self.waits.append((started, time.monotonic()))

            monkeypatch.setattr(candidate_artifacts, "wait_for_save_admission", timed_wait)

    def pressured(self) -> list[tuple[float, int | None]]:
        return [row for row in self.rows if row[1] is not None and row[1] >= self.threshold]

    def calm(self) -> list[tuple[float, int | None]]:
        return [row for row in self.rows if row[1] is not None and row[1] < self.threshold]

    def after_pressure_read(self, count: int, action) -> None:
        """Run ``action`` right after the ``count``-th pressured read from now."""
        self._after_pressure[len(self.pressured()) + count] = action

    def after_calm_read(self, count: int, action) -> None:
        """Run ``action`` right after the ``count``-th calm read from now.

        Core's own checkpoint hook already sampled the calm cgroup while the
        Work was created, so the count is relative to the moment of the call.
        """
        self._after_calm[len(self.calm()) + count] = action


@pytest.fixture
def spawns(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, str]]:
    """Every process the test process starts, with the time it was started."""
    rows: list[tuple[float, str]] = []
    real = subprocess.Popen

    class Recorded(real):
        def __init__(self, args, *positional, **named):
            rows.append((time.monotonic(), args if isinstance(args, str) else " ".join(map(str, list(args)[:3]))))
            super().__init__(args, *positional, **named)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    return rows


def _started_before_the_wait_ended(spawns: list[tuple[float, str]], samples: Samples) -> list[str]:
    """Processes started between the refusing sample and the end of the one wait."""
    [(_, ended)] = samples.waits
    refused = samples.pressured()[0][0]
    return [name for moment, name in spawns if refused < moment <= ended]


def _archive_events(root: Path, event: str | None = None) -> list[dict]:
    path = root / "events.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [row for row in rows if event is None or row["event"] == event]


@pytest.fixture
def fast_wait(monkeypatch: pytest.MonkeyPatch):
    """Shorten the production wait; the red run on the old tree has no such knobs."""

    def configure(*, limit: float, poll: float = 0.02) -> None:
        monkeypatch.setattr(checkpoint_guard, "SAVE_ADMISSION_WAIT_SECONDS", limit, raising=False)
        monkeypatch.setattr(checkpoint_guard, "SAVE_ADMISSION_POLL_SECONDS", poll, raising=False)

    return configure


# -- the bounded wait itself (injected clock, no processes) ----------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self._after: dict[int, object] = {}

    def monotonic(self) -> float:
        return self.now

    def after_sleep(self, count: int, action) -> None:
        self._after[count] = action

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        action = self._after.pop(len(self.sleeps), None)
        if action is not None:
            action()


def _unit_cgroup(tmp_path: Path, *, current: int = 15 * GIB):
    """A 16 GiB cgroup whose 2 GiB reserve puts the threshold at 14 GiB."""
    cgroup = Cgroup(tmp_path / "cgroup", maximum=16 * GIB)
    cgroup.usage(current)
    proc = tmp_path / "self.cgroup"
    proc.write_text("0::/\n")
    budget = memory_budget(cgroup_root=cgroup.root, proc_file=proc, environ={}, reserve_bytes=2 * GIB)
    return cgroup, budget


def _refusal(tmp_path: Path, budget, *, stage: str = "save_candidate_before") -> ControllerMemoryPressure:
    with pytest.raises(ControllerMemoryPressure) as caught:
        check_controller_memory(tmp_path / "evidence", stage=stage, budget=budget)
    return caught.value


def _wait(refusal, budget, clock: Clock, *, allowance=lambda: 60.0, limit: float = 5.0, poll: float = 0.25):
    return checkpoint_guard.wait_for_save_admission(
        refusal,
        allowance=allowance,
        budget=budget,
        wait_seconds=limit,
        poll_seconds=poll,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


def test_wait_limits_are_explicit_and_short():
    assert checkpoint_guard.SAVE_ADMISSION_WAIT_SECONDS == 10.0
    assert checkpoint_guard.SAVE_ADMISSION_POLL_SECONDS == memory_guard.DEFAULT_PRESSURE_POLL_SECONDS == 0.25


@pytest.mark.parametrize(
    ("recovered", "cleared"),
    [(13 * GIB, True), (14 * GIB - 1, True), (14 * GIB, False)],
    ids=["below", "one-byte-below", "exactly-at-threshold"],
)
def test_wait_clears_only_below_the_threshold_that_refused(tmp_path, recovered, cleared):
    cgroup, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock = Clock()
    clock.after_sleep(2, lambda: cgroup.usage(recovered))

    record = _wait(refusal, budget, clock, limit=1.0)

    assert record["threshold_bytes"] == 14 * GIB
    assert record["refused_effective_bytes"] == 15 * GIB
    assert record["last_effective_bytes"] == recovered
    if cleared:
        assert (record["status"], record["reason"]) == ("cleared", None)
        assert record["samples"] == 2 and clock.sleeps == [0.25, 0.25]
        assert record["waited_seconds"] == pytest.approx(0.5)
    else:
        assert (record["status"], record["reason"]) == ("refused", "time_limit")
        assert record["samples"] == 4 and clock.sleeps == [0.25] * 4


def test_wait_ends_at_its_monotonic_limit_under_sustained_pressure(tmp_path):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock = Clock()

    record = _wait(refusal, budget, clock, limit=2.0)

    assert (record["status"], record["reason"]) == ("refused", "time_limit")
    assert clock.sleeps == [0.25] * 8 and record["samples"] == 8
    assert record["limit_seconds"] == 2.0 and record["waited_seconds"] == pytest.approx(2.0)
    assert record["last_effective_bytes"] == 15 * GIB


def test_wait_never_outlasts_the_callers_allowance(tmp_path):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock = Clock()

    record = _wait(refusal, budget, clock, allowance=lambda: 0.625 - clock.now, limit=5.0)

    assert (record["status"], record["reason"]) == ("refused", "allowance_withdrawn")
    assert record["limit_seconds"] == 0.625
    assert clock.sleeps == [0.25, 0.25, 0.125] and clock.now == 0.625


def test_wait_stops_at_the_next_poll_once_cancelled(tmp_path):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock, cancelled = Clock(), []
    clock.after_sleep(1, lambda: cancelled.append(True))

    record = _wait(refusal, budget, clock, allowance=lambda: 0.0 if cancelled else 30.0)

    assert (record["status"], record["reason"]) == ("refused", "allowance_withdrawn")
    assert clock.sleeps == [0.25] and record["samples"] == 1


def _raising_allowance() -> float:
    raise RuntimeError("allowance unavailable")


@pytest.mark.parametrize(
    "allowance",
    [lambda: 0.0, lambda: -5.0, lambda: float("nan"), lambda: None, lambda: True, _raising_allowance],
    ids=["zero", "negative", "nan", "none", "bool", "raises"],
)
def test_without_a_usable_allowance_nothing_is_sampled(tmp_path, monkeypatch, allowance):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    samples = Samples(monkeypatch, 14 * GIB)
    clock = Clock()

    record = _wait(refusal, budget, clock, allowance=allowance)

    assert (record["status"], record["reason"]) == ("not_waited", "no_allowance")
    assert record["samples"] == 0 and clock.sleeps == [] and samples.rows == []


def test_unbounded_allowance_still_ends_at_the_fixed_limit(tmp_path):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock = Clock()

    record = _wait(refusal, budget, clock, allowance=lambda: float("inf"), limit=0.5)

    assert (record["status"], record["reason"]) == ("refused", "time_limit")
    assert record["limit_seconds"] == 0.5 and clock.sleeps == [0.25, 0.25]


@pytest.mark.parametrize("damage", ["current-missing", "limit-unlimited"])
def test_an_unreadable_sample_is_not_recovery(tmp_path, damage):
    cgroup, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock = Clock()

    def degrade() -> None:
        if damage == "current-missing":
            (cgroup.root / "memory.current").unlink()
        else:
            _write(cgroup.root / "memory.max", "max\n")

    clock.after_sleep(1, degrade)
    record = _wait(refusal, budget, clock)

    assert (record["status"], record["reason"]) == ("refused", "unassessable")
    assert clock.sleeps == [0.25] and record["samples"] == 1


def test_a_changed_limit_is_not_the_standard_that_refused(tmp_path):
    cgroup, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    clock = Clock()

    def shrink() -> None:
        # 9 GiB is below both the old 14 GiB and the new 10 GiB threshold.
        _write(cgroup.root / "memory.max", f"{12 * GIB}\n")
        cgroup.usage(9 * GIB)

    clock.after_sleep(1, shrink)
    record = _wait(refusal, budget, clock)

    assert (record["status"], record["reason"]) == ("refused", "standard_changed")
    assert clock.sleeps == [0.25] and record["samples"] == 1


def test_wait_only_reads_cgroup_files(tmp_path, monkeypatch):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    evidence = sorted(path.name for path in (tmp_path / "evidence").iterdir())

    def forbidden(*_args, **_kwargs):
        raise AssertionError("the wait started a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    record = _wait(refusal, budget, Clock(), limit=2.0)

    assert record["status"] == "refused" and record["samples"] == 8
    assert sorted(path.name for path in (tmp_path / "evidence").iterdir()) == evidence
    assert len(json.dumps(record)) < 1024


@pytest.mark.parametrize("stage", ["save_candidate_after", "core_checkpoint_before", "checkpoint_before"])
def test_only_the_unstarted_save_gate_may_wait(tmp_path, stage):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget, stage=stage)
    clock = Clock()

    record = _wait(refusal, budget, clock)

    assert (record["status"], record["reason"]) == ("not_waited", "not_an_unstarted_save_refusal")
    assert clock.sleeps == [] and record["samples"] == 0


def test_a_malformed_refusal_record_may_not_wait(tmp_path):
    _, budget = _unit_cgroup(tmp_path)
    refusal = _refusal(tmp_path, budget)
    refusal.snapshot["memory"]["threshold_bytes"] = 1
    clock = Clock()

    record = _wait(refusal, budget, clock)

    assert (record["status"], record["reason"]) == ("not_waited", "not_an_unstarted_save_refusal")
    assert clock.sleeps == []


# -- the production save entry on a real WorkRuntime -----------------------


class SaveEntry:
    def __init__(self, tmp_path: Path, git_repo_factory, monkeypatch: pytest.MonkeyPatch) -> None:
        self.cgroup = Cgroup(tmp_path / "cgroup")
        monkeypatch.setenv("LONG_HORIZON_MEMORY_CGROUP", str(self.cgroup.root))
        monkeypatch.setenv("LONG_HORIZON_MEMORY_MAX_BYTES", str(LIMIT))
        monkeypatch.delenv("LONG_HORIZON_MEMORY_RESERVE_BYTES", raising=False)
        self.samples = Samples(monkeypatch, THRESHOLD)
        self.repo = git_repo_factory(tmp_path / "repo")
        self.archive = tmp_path / "archive"
        self.runtime = make_evidence_runtime(
            self.repo,
            worktree_root=tmp_path / "trees",
            archive_root=self.archive,
            deadline_unix=time.time() + 3600,
            max_total_bytes=100_000_000,
        )
        self.initial = self.runtime.create_work(request_id="save-admission", contract=CONTRACT)
        self.core_saves: list[str] = []
        self.admissions: list[str] = []
        real_save = WorkRuntime.save_candidate
        real_prepare = candidate_artifacts.prepare_checkpoint

        def counted_save(runtime, handle, **named):
            self.core_saves.append(handle.operation_id)
            return real_save(runtime, handle, **named)

        def counted_prepare(workspace, evidence_root, **named):
            self.admissions.append(named.get("stage"))
            return real_prepare(workspace, evidence_root, **named)

        monkeypatch.setattr(WorkRuntime, "save_candidate", counted_save)
        monkeypatch.setattr(candidate_artifacts, "prepare_checkpoint", counted_prepare)

    def draft(self):
        """What a finished writer leaves: an open handle and an edited checkout."""
        handle = self.runtime.begin_execution(
            self.initial.work_id, expected_revision=self.initial.revision, context="draft", draft=True
        )
        target = handle.workdir / "src" / "production.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(RETRY_SOURCE)
        return handle

    def save(self, handle):
        try:
            return self.runtime.save_candidate(handle, summary="Draft saved.")
        finally:
            handle.close()

    def marker(self) -> Path:
        return marker_path(CampaignReader(self.repo, self.initial.work_id))

    def sealed_source(self, state) -> str:
        return subprocess.run(
            ["git", "-C", str(self.repo), "show", f"{state.candidate.checkpoint}:src/production.py"],
            check=True, capture_output=True, text=True,
        ).stdout

    def waits(self) -> list[dict]:
        return _archive_events(self.archive, "save_admission_wait")


@pytest.fixture
def entry(tmp_path, git_repo_factory, monkeypatch) -> SaveEntry:
    return SaveEntry(tmp_path, git_repo_factory, monkeypatch)


@posix_only
def test_transient_pressure_at_the_unstarted_save_keeps_the_draft(entry, fast_wait, spawns):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()
    # The wait's first poll still sees the pressure; its second does not.
    entry.samples.after_pressure_read(FIRST_POLL, entry.cgroup.calm)

    state = entry.save(handle)

    assert state.candidate.tree != entry.initial.candidate.tree
    assert entry.sealed_source(state) == RETRY_SOURCE
    assert entry.core_saves == [handle.operation_id]
    assert state.revision == entry.initial.revision + 1
    assert entry.admissions == ["save_candidate", "save_candidate"]
    assert handle._closed and not entry.marker().exists()
    [wait] = entry.waits()
    assert wait["work_id"] == state.work_id and wait["operation_id"] == handle.operation_id
    assert wait["readmitted"] is True
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("cleared", None)
    assert wait["wait"]["samples"] == 2
    assert wait["wait"]["refused_effective_bytes"] == EFFECTIVE and wait["wait"]["threshold_bytes"] == THRESHOLD
    assert wait["wait"]["last_effective_bytes"] == CALM
    assert len(_archive_events(entry.archive, "worker_sealed")) == 1
    assert _archive_events(entry.archive, "memory_pressure") == []
    # No refusal record is left looking like this save's outcome.
    assert not (entry.archive / REFUSAL_RECORD).exists()
    waited_out = read_memory_checkpoint(entry.archive / CLEARED_REFUSAL_RECORD)
    assert waited_out["stage"] == "save_candidate_before"
    assert waited_out["memory"]["effective_bytes"] == EFFECTIVE
    assert _started_before_the_wait_ended(spawns, entry.samples) == []


@posix_only
def test_sustained_pressure_refuses_exactly_as_before_after_the_bounded_wait(entry, fast_wait, spawns):
    fast_wait(limit=0.2)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    assert entry.core_saves == [] and entry.admissions == ["save_candidate"]
    assert handle._closed and not entry.marker().exists()
    current = entry.runtime.read_work(entry.initial.work_id)
    assert current.candidate == entry.initial.candidate and current.revision == entry.initial.revision
    [wait] = entry.waits()
    assert wait["readmitted"] is False
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("refused", "time_limit")
    assert wait["wait"]["samples"] >= 2 and wait["wait"]["limit_seconds"] == 0.2
    assert 0.2 <= wait["wait"]["waited_seconds"] < 5.0
    [refused] = _archive_events(entry.archive, "memory_pressure")
    assert refused["reset"] == "reset" and refused["operation_id"] == handle.operation_id
    assert read_json(entry.archive / REFUSAL_RECORD)["sha256"] == caught.value.snapshot["sha256"]
    assert not (entry.archive / CLEARED_REFUSAL_RECORD).exists()
    assert _archive_events(entry.archive, "worker_sealed") == []
    assert _started_before_the_wait_ended(spawns, entry.samples) == []


@posix_only
def test_a_runtime_without_an_allowance_keeps_the_single_sample_refusal(entry, fast_wait):
    fast_wait(limit=2.0)
    handle = entry.draft()
    entry.cgroup.pressure()

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    # One discovery read and one decision read, as the gate has always made.
    assert len(entry.samples.pressured()) == GATE_READS
    assert entry.core_saves == [] and entry.admissions == ["save_candidate"]
    assert entry.waits() == [] and handle._closed and not entry.marker().exists()


@posix_only
def test_a_withdrawn_allowance_refuses_without_polling(entry, fast_wait):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 0.0
    handle = entry.draft()
    entry.cgroup.pressure()

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    assert len(entry.samples.pressured()) == GATE_READS
    assert entry.core_saves == [] and entry.admissions == ["save_candidate"]
    [wait] = entry.waits()
    assert wait["readmitted"] is False
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("not_waited", "no_allowance")


@posix_only
def test_pressure_that_returns_at_the_one_readmission_is_final(entry, fast_wait):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()
    entry.samples.after_pressure_read(FIRST_POLL, entry.cgroup.calm)
    # The first calm read is the poll that ends the wait.
    entry.samples.after_calm_read(1, entry.cgroup.pressure)

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert entry.admissions == ["save_candidate", "save_candidate"] and entry.core_saves == []
    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    persisted = read_json(entry.archive / REFUSAL_RECORD)
    assert persisted["sha256"] == caught.value.snapshot["sha256"]
    waited_out = read_memory_checkpoint(entry.archive / CLEARED_REFUSAL_RECORD)
    assert waited_out["sha256"] != persisted["sha256"]
    assert waited_out["created_at_unix"] < persisted["created_at_unix"]
    [wait] = entry.waits()
    assert wait["readmitted"] is True and wait["wait"]["status"] == "cleared"
    assert handle._closed and not entry.marker().exists()
    assert entry.runtime.read_work(entry.initial.work_id).candidate == entry.initial.candidate


@posix_only
def test_an_operation_that_changed_hands_during_the_wait_is_not_saved(entry, fast_wait):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()

    def hand_over() -> None:
        operation = read_json(entry.marker())
        operation["id"] = "f" * 32
        write_json_atomic(entry.marker(), operation)
        entry.cgroup.calm()

    entry.samples.after_pressure_read(FIRST_POLL, hand_over)

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    assert entry.admissions == ["save_candidate"] and entry.core_saves == []
    [wait] = entry.waits()
    assert wait["wait"]["status"] == "cleared" and wait["readmitted"] is False
    assert read_json(entry.archive / REFUSAL_RECORD)["sha256"] == caught.value.snapshot["sha256"]
    assert not (entry.archive / CLEARED_REFUSAL_RECORD).exists()
    assert handle._closed


@posix_only
def test_no_second_execution_can_begin_on_the_work_while_the_save_waits(entry, fast_wait):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()
    entry.cgroup.pressure()
    attempts: list[str] = []

    def begin_another() -> None:
        try:
            entry.runtime.begin_execution(
                entry.initial.work_id, expected_revision=entry.initial.revision, context="second", draft=True
            )
        except Exception as error:
            attempts.append(f"{type(error).__name__}: {error}")
        entry.cgroup.calm()

    entry.samples.after_pressure_read(FIRST_POLL, begin_another)

    state = entry.save(handle)

    assert attempts == ["RuntimeStateError: Campaign is locked by another operation"]
    assert entry.core_saves == [handle.operation_id] and entry.sealed_source(state) == RETRY_SOURCE


@posix_only
def test_a_failing_wait_keeps_the_original_refusal(entry, fast_wait, monkeypatch):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0

    def broken(refusal, **named):
        raise OSError("cgroup files went away")

    monkeypatch.setattr(candidate_artifacts, "wait_for_save_admission", broken)
    handle = entry.draft()
    entry.cgroup.pressure()

    with pytest.raises(ControllerMemoryPressure) as caught:
        entry.save(handle)

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    assert entry.admissions == ["save_candidate"] and entry.core_saves == []
    [wait] = entry.waits()
    assert wait["readmitted"] is False
    assert wait["wait"] == {
        "schema": checkpoint_guard.SAVE_ADMISSION_SCHEMA,
        "status": "refused",
        "reason": "wait_failed",
        "error": "OSError",
    }
    assert handle._closed and not entry.marker().exists()


@posix_only
def test_an_oversized_candidate_is_refused_without_waiting(entry, fast_wait, monkeypatch):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0
    monkeypatch.setenv("LH_MAX_CANDIDATE_BYTES", "1")
    handle = entry.draft()

    with pytest.raises(CandidateTooLarge):
        entry.save(handle)

    assert entry.admissions == ["save_candidate"] and entry.core_saves == []
    assert entry.waits() == [] and handle._closed and not entry.marker().exists()


@posix_only
def test_a_save_with_headroom_is_admitted_once_and_never_waits(entry, fast_wait):
    fast_wait(limit=2.0)
    entry.runtime.save_admission_allowance = lambda: 30.0
    handle = entry.draft()

    state = entry.save(handle)

    assert entry.sealed_source(state) == RETRY_SOURCE
    assert entry.admissions == ["save_candidate"] and entry.core_saves == [handle.operation_id]
    assert state.revision == entry.initial.revision + 1
    assert entry.waits() == [] and entry.samples.pressured() == []
    assert not (entry.archive / REFUSAL_RECORD).exists()


# -- the controller's allowance ---------------------------------------------


def _controller(tmp_path, git_repo_factory):
    return LongHorizonBenchmark(trial(tmp_path, git_repo_factory), plugin=plain_plugin([]))


def test_controller_allowance_is_the_time_left_in_the_admitted_model_window(tmp_path, git_repo_factory):
    controller = _controller(tmp_path, git_repo_factory)
    controller._execution_thread = threading.get_ident()
    now = [1000.0]
    # Before a window is admitted nothing may wait.
    assert controller._save_admission_allowance() == 0.0
    controller._budget = SimpleNamespace(clock=lambda: now[0])
    controller._window = BudgetWindow(900.0, 1040.0, 1040.0, 0.0)
    assert controller._save_admission_allowance() == 40.0
    now[0] = 1039.5
    assert controller._save_admission_allowance() == 0.5
    for expired in (1040.0, 1300.0):
        now[0] = expired
        assert controller._save_admission_allowance() == 0.0


def test_controller_allowance_is_withdrawn_by_cancellation_and_off_the_core_thread(tmp_path, git_repo_factory):
    controller = _controller(tmp_path, git_repo_factory)
    controller._budget = SimpleNamespace(clock=lambda: 1000.0)
    controller._window = BudgetWindow(900.0, 1040.0, 1040.0, 0.0)
    # Until Core execution has started, no thread is the writer thread.
    assert controller._save_admission_allowance() == 0.0
    controller._execution_thread = threading.get_ident()
    assert controller._save_admission_allowance() == 40.0
    # The early audit saves on a thread it may abandon at its own deadline.
    elsewhere: list[float] = []
    thread = threading.Thread(target=lambda: elsewhere.append(controller._save_admission_allowance()))
    thread.start()
    thread.join()
    assert elsewhere == [0.0]
    controller.request_shutdown(None)
    assert controller._save_admission_allowance() == 0.0


@posix_only
def test_a_save_on_the_audit_thread_refuses_at_once(entry, fast_wait, tmp_path, git_repo_factory):
    """The early audit saves through ``_run_before_deadline`` and may abandon that thread."""
    fast_wait(limit=2.0)
    controller = LongHorizonBenchmark(trial(tmp_path / "other", git_repo_factory), plugin=plain_plugin([]))
    now = time.time()
    controller._budget = SimpleNamespace(clock=time.time)
    controller._window = BudgetWindow(now - 10.0, now + 1000.0, now + 1000.0, 0.0)
    controller._execution_thread = threading.get_ident()
    entry.runtime.save_admission_allowance = controller._save_admission_allowance
    # The same allowance grants time to a save on the Core writer thread.
    assert controller._save_admission_allowance() > 900.0
    handle = entry.draft()
    entry.cgroup.pressure()

    try:
        with pytest.raises(ControllerMemoryPressure) as caught:
            _run_before_deadline(now + 60.0, entry.runtime.save_candidate, handle, summary="Audit repair.")
    finally:
        handle.close()

    assert controller_memory_diagnostic(caught.value) == TRIAL_RECORD
    assert len(entry.samples.pressured()) == GATE_READS
    assert entry.core_saves == [] and entry.admissions == ["save_candidate"]
    [wait] = entry.waits()
    assert wait["readmitted"] is False
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("not_waited", "no_allowance")
    assert not entry.marker().exists()


# -- the hosted production entry with a real leftover tool process ---------


class LeftoverTool:
    """A real process standing for memory that tools of a finished writer still hold.

    ``writer_returned`` does what the native writer teardown does to its
    process group: SIGKILL without waiting for the members. The stand-in
    cgroup is cleared only after the kernel has really ended the process and
    the product, having refused, has polled the cgroup that many times and
    still found the pressure. A product that takes one sample and gives up
    therefore never sees the memory return, however fast it would.
    """

    def __init__(self, cgroup: Cgroup, samples: Samples, *, released_after_polls: int | None) -> None:
        self.cgroup, self.samples, self.released_after_polls = cgroup, samples, released_after_polls
        self.process: subprocess.Popen | None = None
        self.accounting: threading.Thread | None = None
        self.closed = threading.Event()
        self.launches = 0
        self.returned_at: float | None = None

    def started_by_writer(self) -> None:
        self.launches += 1
        self.process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(600)"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.cgroup.pressure()

    def writer_returned(self) -> None:
        self.returned_at = time.monotonic()
        if self.released_after_polls is None:
            # The tool left the writer's process group; nothing ends it.
            return
        os.killpg(self.process.pid, signal.SIGKILL)
        self.accounting = threading.Thread(target=self._account, daemon=True)
        self.accounting.start()

    def _account(self) -> None:
        self.process.wait()
        needed = GATE_READS + WAIT_SETUP_READS + self.released_after_polls
        while not self.closed.wait(0.005):
            if len(self.samples.pressured()) >= needed:
                self.cgroup.calm()
                return

    def close(self) -> None:
        self.closed.set()
        if self.process is not None and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()
        if self.accounting is not None:
            self.accounting.join(timeout=30)


class WriterAgent(RetryAgent):
    """Scripted roles; the worker's chosen turn leaves a tool process behind."""

    def __init__(self, role, calls, *, tool=None, pressure_on=None, later_writes=None, on_return=None, **options):
        super().__init__(role, calls, **options)
        self.tool, self.pressure_on = tool, pressure_on
        self.later_writes, self.on_return = later_writes or {}, on_return

    def run_turn(self, request):
        label = call_label(self.role, request.prompt)
        pressured = self.role == "worker" and self.tool is not None and label == self.pressure_on
        if pressured:
            self.tool.started_by_writer()
        result = super().run_turn(request)
        if self.role == "worker" and label not in ("p0", "retry"):
            for name, value in self.later_writes.items():
                path = request.workdir / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(value)
        if pressured:
            if self.on_return is not None:
                self.on_return()
            self.tool.writer_returned()
        return result


def _scripted(calls, **options):
    return GenericPlugin(
        name="leftover-tool",
        capabilities=Capabilities(True, True, True, True),
        resolve=lambda workspace, args: ExecutionBinding("leftover-tool-v1", {"runtime": "scripted"}),
        adapter_factory=lambda role, **kwargs: WriterAgent(role, calls, **options),
    )


class Pressure:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.cgroup = Cgroup(tmp_path / "cgroup")
        monkeypatch.setenv("LONG_HORIZON_MEMORY_CGROUP", str(self.cgroup.root))
        monkeypatch.setenv("LONG_HORIZON_MEMORY_MAX_BYTES", str(LIMIT))
        monkeypatch.delenv("LONG_HORIZON_MEMORY_RESERVE_BYTES", raising=False)
        self.samples = Samples(monkeypatch, THRESHOLD)
        self.core_saves: list[str] = []
        self.tools: list[LeftoverTool] = []
        real_save = WorkRuntime.save_candidate

        def counted_save(runtime, handle, **named):
            self.core_saves.append(handle.operation_id)
            return real_save(runtime, handle, **named)

        monkeypatch.setattr(WorkRuntime, "save_candidate", counted_save)

    def tool(self, *, released_after_polls: int | None) -> LeftoverTool:
        value = LeftoverTool(self.cgroup, self.samples, released_after_polls=released_after_polls)
        self.tools.append(value)
        return value


@pytest.fixture
def pressure(tmp_path, monkeypatch):
    value = Pressure(tmp_path, monkeypatch)
    yield value
    for tool in value.tools:
        tool.close()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


async def _hosted(tmp_path, git_repo_factory, monkeypatch, pressure, **options):
    """The evaluated job arguments through run_lh_document; only the roles are scripted."""
    monkeypatch.setattr("jiuwenswarm.lh.suite.prepare_suite", stop_after_retry)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cli, "_default_worker_bin", lambda: tmp_path / "jiuwenswarm-process")
    monkeypatch.setattr(cli, "_default_config_template", lambda: tmp_path / "config.yaml")
    monkeypatch.delenv(run_json.HOST_DEADLINE_ENV, raising=False)
    repo = git_repo_factory(tmp_path / "repo")
    before = _git(repo, "rev-parse", "HEAD", "HEAD^{tree}").split()
    source = _doc(tmp_path, repo, timeout=None, name="request.json")
    inner = [value for value in shlex.split(JOB_EXTRA_ARGS) if value != "--lh"]
    calls: list = []
    monkeypatch.setattr(cli, "load_plugin", lambda _options: _scripted(calls, **options))
    stream = io.StringIO()
    result = await run_lh_document(str(source), inner, OneShotWriter(stream, request_id="job-save-admission"))
    finished = _finished(_records(stream))
    selection = Path(finished["outcome"]["selection"])
    return SimpleNamespace(
        result=result,
        finished=finished,
        report=json.loads(selection.read_text()),
        labels=[row[0] for row in calls],
        repo=repo,
        head_unchanged=before == _git(repo, "rev-parse", "HEAD", "HEAD^{tree}").split(),
        status=_git(repo, "status", "--porcelain"),
        waits=_archive_events(selection.parent / "candidate-artifacts", "save_admission_wait"),
        sealed=_archive_events(selection.parent / "candidate-artifacts", "worker_sealed"),
        refusal_records=sorted(
            str(path.relative_to(selection.parent))
            for path in selection.parent.glob("**/controller-memory-checkpoint*.json")
        ),
    )


@posix_only
@pytest.mark.asyncio
async def test_hosted_draft_survives_pressure_from_a_tool_that_already_ended(
    tmp_path, git_repo_factory, monkeypatch, pressure, fast_wait, spawns
):
    fast_wait(limit=10.0, poll=0.05)
    tool = pressure.tool(released_after_polls=2)

    run = await _hosted(
        tmp_path, git_repo_factory, monkeypatch, pressure,
        tool=tool, pressure_on="p0", p0_writes={"src/production.py": RETRY_SOURCE},
    )

    finished, stages = run.finished, run.report["long_horizon"]["stages"]
    # The same single writer call and one Core save of its checkout.
    assert run.labels == ["p0"] and tool.launches == 1
    assert len(pressure.core_saves) == 1
    # The Work's own non-empty draft is what was published.
    assert run.result.exit_code == 0 and finished["apply_error"] is None
    assert finished["outcome"]["internal_failure"] is False
    assert finished["outcome"]["stop_reason"] != "memory_pressure" and "memory_pressure" not in finished
    assert finished["applied_files"] == ["src/production.py"]
    assert (run.repo / "src" / "production.py").read_text() == RETRY_SOURCE
    assert run.head_unchanged and run.status.split() == ["??", "src/production.py"]
    assert stages["p0"]["candidate_tree"] != stages["s0"]["candidate_tree"]
    assert finished["publication"] == {"selected_tree": stages["p0"]["candidate_tree"], "has_task_changes": True}
    assert run.report["core_candidate"]["tree"] == stages["p0"]["candidate_tree"]
    # The wait saw the trial's pressure and ended at the threshold that refused.
    [wait] = run.waits
    assert wait["readmitted"] is True and wait["wait"]["status"] == "cleared"
    assert wait["wait"]["refused_effective_bytes"] == EFFECTIVE and wait["wait"]["threshold_bytes"] == THRESHOLD
    assert wait["wait"]["last_effective_bytes"] < THRESHOLD
    # The wait polled at least twice while the pressure was still there.
    assert wait["wait"]["samples"] >= 3
    assert len(pressure.samples.pressured()) >= GATE_READS + WAIT_SETUP_READS + 2
    assert wait["wait"]["waited_seconds"] < 10.0
    assert run.refusal_records == [
        "candidate-artifacts/" + CLEARED_REFUSAL_RECORD,
        CLEARED_REFUSAL_RECORD,
    ]
    # The published diff is the Work's own: the candidate of the very operation
    # that was refused and then waited, not a fallback and not an archive copy.
    published = run.report["export"]["candidate"]
    assert run.report["export_status"] == "exported"
    assert published == run.report["core_candidate"] == run.report["candidate"]
    assert published["work_id"] == run.report["work_id"] == wait["work_id"] == finished["outcome"]["work_id"]
    assert published["tree"] == stages["p0"]["candidate_tree"]
    assert Path(published["artifact"]).parent.name == "work-" + wait["operation_id"]
    [sealed] = run.sealed
    assert sealed["candidate"] == published
    assert _started_before_the_wait_ended(spawns, pressure.samples) == []


@posix_only
@pytest.mark.asyncio
async def test_hosted_sustained_pressure_reports_the_original_failure(
    tmp_path, git_repo_factory, monkeypatch, pressure, fast_wait, spawns
):
    fast_wait(limit=0.4, poll=0.05)
    tool = pressure.tool(released_after_polls=None)

    run = await _hosted(
        tmp_path, git_repo_factory, monkeypatch, pressure,
        tool=tool, pressure_on="p0", p0_writes={"src/production.py": RETRY_SOURCE},
    )

    finished = run.finished
    assert run.labels == ["p0"] and tool.launches == 1 and pressure.core_saves == []
    assert run.result.exit_code == 3
    assert finished["outcome"]["internal_failure"] is True
    assert finished["outcome"]["stop_reason"] == "memory_pressure"
    assert finished["memory_pressure"] == TRIAL_RECORD
    assert finished["applied_files"] == [] and finished["apply_error"] is None
    assert not (run.repo / "src" / "production.py").exists()
    assert run.head_unchanged and run.status == ""
    assert finished.get("publication", {}).get("has_task_changes") is not True
    [wait] = run.waits
    assert wait["readmitted"] is False
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("refused", "time_limit")
    assert wait["wait"]["limit_seconds"] == 0.4 and wait["wait"]["waited_seconds"] < 5.0
    assert run.refusal_records == ["candidate-artifacts/" + REFUSAL_RECORD, REFUSAL_RECORD]
    assert run.sealed == []
    assert _started_before_the_wait_ended(spawns, pressure.samples) == []


@posix_only
@pytest.mark.asyncio
async def test_hosted_unchanged_draft_stays_unchanged_after_the_wait(
    tmp_path, git_repo_factory, monkeypatch, pressure, fast_wait
):
    fast_wait(limit=10.0, poll=0.05)
    tool = pressure.tool(released_after_polls=2)

    run = await _hosted(tmp_path, git_repo_factory, monkeypatch, pressure, tool=tool, pressure_on="p0")

    finished, stages = run.finished, run.report["long_horizon"]["stages"]
    # The writer changed nothing: the saved draft is the frozen source, the
    # opt-in extra draft still runs once, and no diff is invented.
    assert run.labels == ["p0", "retry"] and tool.launches == 1
    assert len(pressure.core_saves) == 2
    assert stages["p0"]["candidate_tree"] == stages["s0"]["candidate_tree"]
    assert finished["outcome"]["stop_reason"] != "memory_pressure" and "memory_pressure" not in finished
    assert finished["applied_files"] == [] and run.status == "" and run.head_unchanged
    assert finished.get("publication", {}).get("has_task_changes") is not True
    [wait] = run.waits
    assert wait["readmitted"] is True and wait["wait"]["status"] == "cleared"


async def _direct(tmp_path, git_repo_factory, pressure, *, holder=None, **options):
    """LongHorizonBenchmark.run on the original-task workflow, roles scripted."""
    args = trial(tmp_path, git_repo_factory, max_role_calls=4)
    calls: list = []
    controller = LongHorizonBenchmark(args, plugin=_scripted(calls, **options))
    if holder is not None:
        holder.append(controller)
    outcome = await controller.run()
    report = json.loads(outcome.selection.read_text())
    return SimpleNamespace(
        outcome=outcome,
        report=report,
        labels=[row[0] for row in calls],
        stages=report["long_horizon"]["stages"],
        export_tree=(report["export"] or {}).get("candidate", {}).get("tree"),
        waits=_archive_events(args.output / "candidate-artifacts", "save_admission_wait"),
        args=args,
    )


@posix_only
@pytest.mark.asyncio
async def test_a_sealed_draft_is_still_delivered_when_a_later_save_stays_refused(
    tmp_path, git_repo_factory, pressure, fast_wait
):
    fast_wait(limit=0.4, poll=0.05)
    tool = pressure.tool(released_after_polls=None)

    run = await _direct(
        tmp_path, git_repo_factory, pressure,
        tool=tool, pressure_on="p1", p0_writes={"src/production.py": RETRY_SOURCE},
        later_writes={"src/later.py": "LATER = True\n"},
    )

    assert run.labels.count("p0") == 1 and run.labels.count("p1") == 1 and tool.launches == 1
    assert run.outcome.internal_failure is True and run.outcome.stop_reason == "memory_pressure"
    assert outcome_exit_code(run.outcome) == 3 and run.outcome.candidate_available is True
    assert run.outcome.controller_memory_diagnostic == TRIAL_RECORD
    # Only the draft sealed before the refusal is exported.
    assert run.export_tree == run.stages["p0"]["candidate_tree"] != run.stages["s0"]["candidate_tree"]
    assert len(pressure.core_saves) == 1
    [wait] = run.waits
    assert wait["readmitted"] is False and wait["wait"]["reason"] == "time_limit"


@posix_only
@pytest.mark.asyncio
async def test_a_later_draft_is_kept_too_when_its_pressure_clears(
    tmp_path, git_repo_factory, pressure, fast_wait
):
    fast_wait(limit=10.0, poll=0.05)
    tool = pressure.tool(released_after_polls=2)

    run = await _direct(
        tmp_path, git_repo_factory, pressure,
        tool=tool, pressure_on="p1", p0_writes={"src/production.py": RETRY_SOURCE},
        later_writes={"src/later.py": "LATER = True\n"},
    )

    assert run.labels.count("p0") == 1 and run.labels.count("p1") == 1 and tool.launches == 1
    assert run.outcome.stop_reason != "memory_pressure"
    assert run.outcome.controller_memory_diagnostic is None
    assert len(pressure.core_saves) == 2
    assert run.export_tree not in (run.stages["p0"]["candidate_tree"], run.stages["s0"]["candidate_tree"])
    [wait] = run.waits
    assert wait["readmitted"] is True and wait["wait"]["status"] == "cleared"


@posix_only
@pytest.mark.asyncio
async def test_a_cancelled_invocation_does_not_wait_for_headroom(
    tmp_path, git_repo_factory, pressure, fast_wait
):
    fast_wait(limit=10.0, poll=0.05)
    tool = pressure.tool(released_after_polls=2)
    holder: list = []

    run = await _direct(
        tmp_path, git_repo_factory, pressure, holder=holder,
        tool=tool, pressure_on="p0", p0_writes={"src/production.py": RETRY_SOURCE},
        on_return=lambda: holder[0].request_shutdown(None),
    )

    assert run.labels == ["p0"] and pressure.core_saves == []
    assert run.outcome.internal_failure is True and run.outcome.stop_reason == "memory_pressure"
    assert run.outcome.controller_memory_diagnostic == TRIAL_RECORD
    assert run.export_tree in (None, run.stages["s0"]["candidate_tree"])
    [wait] = run.waits
    assert wait["readmitted"] is False
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("not_waited", "no_allowance")
    assert wait["wait"]["samples"] == 0


@posix_only
@pytest.mark.asyncio
async def test_a_closed_model_window_leaves_no_time_to_wait(
    tmp_path, git_repo_factory, pressure, fast_wait
):
    fast_wait(limit=10.0, poll=0.05)
    tool = pressure.tool(released_after_polls=2)
    holder: list = []

    def close_window() -> None:
        controller = holder[0]
        window = controller._window
        closed = controller._budget.clock() - 1.0
        controller._window = BudgetWindow(window.started_at, closed, closed, 0.0)

    run = await _direct(
        tmp_path, git_repo_factory, pressure, holder=holder,
        tool=tool, pressure_on="p0", p0_writes={"src/production.py": RETRY_SOURCE},
        on_return=close_window,
    )

    assert run.labels == ["p0"] and pressure.core_saves == []
    assert run.outcome.internal_failure is True and run.outcome.stop_reason == "memory_pressure"
    assert run.outcome.controller_memory_diagnostic == TRIAL_RECORD
    [wait] = run.waits
    assert (wait["wait"]["status"], wait["wait"]["reason"]) == ("not_waited", "no_allowance")
    assert wait["wait"]["samples"] == 0
