"""Entry-path tests for the run-JSON host deadline handoff."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
from jiuwenswarm.lh import cli, run_json
from jiuwenswarm.lh.controller import BenchmarkOutcome, finish_grace_seconds
from test_lh_run_json import accepted_export  # noqa: F401 - shared real accepted export

ENTRY = 1_000_000.0
HOST_KEYS = {
    "budget_source",
    "deadline_unix",
    "hard_deadline_unix",
    "hard_deadline_source",
    "host_deadline_unix",
    "publish_reserve_seconds",
}


class _Clock:
    def __init__(self, current: float = ENTRY) -> None:
        self.current = current

    def __call__(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += seconds


@pytest.fixture(autouse=True)
def _no_inherited_host_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(run_json.HOST_DEADLINE_ENV, raising=False)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    value = _Clock()
    monkeypatch.setattr(run_json.time, "time", value)
    return value


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("VALUE = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _doc(tmp_path: Path, repo: Path, *, timeout: float | None = 600, name: str = "run.json") -> Path:
    document = {
        "schema_version": "0.1", "type": "run", "input": "set VALUE to 2",
        "mode": "agent.code.normal", "max_turns": 500,
        "workspace": {"cwd": str(repo), "project_dir": str(repo), "trusted_dirs": [str(repo)]},
    }
    if timeout is not None:
        document["timeout_seconds"] = timeout
    path = tmp_path / name
    path.write_text(json.dumps(document))
    return path


def _support(tmp_path: Path) -> list[str]:
    worker = tmp_path / "jiuwenswarm-process"
    worker.write_text("#!/bin/sh\n")
    config = tmp_path / "config.yaml"
    config.write_text("{}\n")
    return ["--worker-bin", str(worker), "--config-template", str(config), "--output", str(tmp_path / "lh-out")]


def _records(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def _enabled(records: list[dict]) -> dict:
    return next(record["payload"] for record in records
                if record.get("type") == "event" and record.get("event_type") == "lh.enabled")


def _finished(records: list[dict]) -> dict:
    return next(record["payload"] for record in records
                if record.get("type") == "event" and record.get("event_type") == "lh.finished")


def _controller(captured: dict, outcome: BenchmarkOutcome | None = None):
    async def fake(options):
        captured["budget_seconds"] = options.budget_seconds
        captured["budget_started_at_unix"] = options.budget_started_at_unix
        captured["workflow"] = options.workflow
        return outcome or BenchmarkOutcome(None, False, "budget_exhausted", "work-captured")

    return fake


def _run(tmp_path: Path, source: Path, args: list[str], monkeypatch: pytest.MonkeyPatch,
         captured: dict, outcome: BenchmarkOutcome | None = None):
    monkeypatch.setattr(cli, "run_controller", _controller(captured, outcome))
    stream = io.StringIO()
    result = asyncio.run(run_json.run_lh_document(
        str(source), [*_support(tmp_path), *args], OneShotWriter(stream, request_id="req-host"),
    ))
    return result, _records(stream)


def _partial_outcome(tmp_path: Path) -> BenchmarkOutcome:
    return BenchmarkOutcome(
        tmp_path / "selection.json", False, "delivered", "work-publish", candidate_available=True,
    )


def _fake_apply(applied: dict, evidence: dict | None = None):
    def apply(selection, live, core, baseline, *, work_id, deadline, cancelled=None,
              hard_deadline=None, publication_evidence=None):
        applied.update(
            selection=selection, live=live, core=core, baseline=baseline, work_id=work_id,
            deadline=deadline, hard_deadline=hard_deadline,
            publication_evidence=publication_evidence,
        )
        if evidence is not None:
            publication_evidence.update(evidence)
        return [], None

    return apply


def test_benchmark_json_budget_is_not_clamped_to_the_workflow_default(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=10_800)
    captured: dict = {}

    _, _ = _run(tmp_path, source, ["--workflow", "benchmark"], monkeypatch, captured)

    # The run JSON is the only supplied duration, so it sets the controller
    # budget even though benchmark's implicit default is only one hour.
    assert captured["budget_seconds"] == 10_800.0
    assert captured["budget_started_at_unix"] == ENTRY


def test_host_timeout_reserves_export_time_and_passes_the_hard_window(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=10_800)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    result, records = _run(
        tmp_path, source,
        ["--workflow", "benchmark", "--host-timeout-seconds", "10200"],
        monkeypatch, captured, _partial_outcome(tmp_path),
    )

    reserve = finish_grace_seconds(10_200)
    assert reserve == 30.0
    assert result.exit_code == 0
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 10_200 - reserve
    enabled = _enabled(records)
    assert enabled["budget_seconds"] == 10_200 - reserve
    assert enabled["budget_source"] == "host_timeout"
    assert enabled["deadline_unix"] == ENTRY + 10_200 - reserve
    assert enabled["hard_deadline_unix"] == ENTRY + 10_200
    assert enabled["hard_deadline_source"] == "host_timeout"
    assert enabled["host_deadline_unix"] == ENTRY + 10_200
    assert enabled["publish_reserve_seconds"] == reserve
    finished = _finished(records)
    assert finished["budget_seconds"] == 10_200 - reserve
    assert finished["hard_deadline_unix"] == ENTRY + 10_200
    assert finished["verified_workspace_tree"] is None
    # No explicit model cutoff is shorter than the host ceiling, so the whole
    # end-to-end publication window is available to the export.
    assert applied["deadline"] == ENTRY + 10_200
    assert applied["hard_deadline"] == ENTRY + 10_200


def test_explicit_short_model_budget_keeps_its_own_cutoff(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path, source,
        ["--host-timeout-seconds", "10200", "--budget-seconds", "5000"],
        monkeypatch, captured, _partial_outcome(tmp_path),
    )

    assert captured["budget_seconds"] == 5_000.0
    enabled = _enabled(records)
    assert enabled["budget_source"] == "cli_budget"
    assert enabled["deadline_unix"] == ENTRY + 5_000
    assert enabled["hard_deadline_unix"] == ENTRY + 10_200
    # The explicit traditional accepted window is earlier than the host; do
    # not silently extend it to the host deadline.
    assert applied["deadline"] == ENTRY + 5_000
    assert applied["hard_deadline"] == ENTRY + 10_200


def test_model_budget_at_the_reserve_boundary_still_leaves_publish_time(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path, source,
        ["--host-timeout-seconds", "10200", "--budget-seconds", "10190"],
        monkeypatch, captured, _partial_outcome(tmp_path),
    )

    # The controller cutoff is min(10190, 10200 - reserve) = 10170, so the
    # publication handoff gets the full end-to-end host window.
    assert captured["budget_seconds"] == 10_170.0
    assert _enabled(records)["budget_source"] == "host_timeout"
    assert applied["deadline"] == ENTRY + 10_200
    assert applied["hard_deadline"] == ENTRY + 10_200


def test_relaxed_model_budget_never_expands_the_absolute_host_epoch(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    host = ENTRY + 50
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(host))
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path, source, ["--budget-seconds", "20000"], monkeypatch, captured,
        _partial_outcome(tmp_path),
    )

    reserve = finish_grace_seconds(50)
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 50 - reserve
    enabled = _enabled(records)
    assert enabled["budget_source"] == "host_deadline"
    assert enabled["deadline_unix"] == host - reserve
    assert enabled["hard_deadline_unix"] == host
    assert enabled["host_deadline_unix"] == host
    assert enabled["publish_reserve_seconds"] == reserve
    assert applied["deadline"] == host
    assert applied["hard_deadline"] == host


def test_host_limits_take_the_earliest_of_flag_epoch_and_json(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=10_800)
    epoch = ENTRY + 1_000
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(epoch))
    captured: dict = {}

    _, records = _run(
        tmp_path, source,
        ["--host-timeout-seconds", "5000", "--budget-seconds", "20000"],
        monkeypatch, captured,
    )

    reserve = finish_grace_seconds(1_000)
    enabled = _enabled(records)
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 1_000 - reserve
    assert enabled["budget_source"] == "host_deadline"
    assert enabled["hard_deadline_unix"] == epoch
    assert enabled["hard_deadline_source"] == "host_deadline"
    assert enabled["host_deadline_unix"] == epoch  # flag 5000 is later


def test_unhosted_json_timeout_does_not_hard_cap_an_explicit_cli_budget(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    result, records = _run(
        tmp_path, source, ["--budget-seconds", "7200"], monkeypatch, captured,
        _partial_outcome(tmp_path),
    )

    assert result.exit_code == 0
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 7_200.0
    # Unhosted output keeps exactly the old clock shape; an explicit CLI model
    # budget outranks the shorter run-JSON timeout, which is not a hard cap.
    assert not (HOST_KEYS & set(_enabled(records)))
    assert not (HOST_KEYS & set(_finished(records)))
    assert _enabled(records)["budget_seconds"] == 7_200.0
    # Accepted publication keeps the explicit model deadline; no host ceiling
    # means there is no separate hard deadline.
    assert applied["deadline"] == ENTRY + 7_200
    assert applied.get("hard_deadline") is None


def test_future_cli_origin_cannot_postpone_a_host_limit(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    captured: dict = {}

    _, records = _run(
        tmp_path, source,
        ["--host-timeout-seconds", "30", "--budget-seconds", "10000",
         "--budget-started-at-unix", str(ENTRY + 5000)],
        monkeypatch, captured,
    )

    reserve = finish_grace_seconds(30)
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 30 - reserve
    assert _enabled(records)["hard_deadline_unix"] == ENTRY + 30


def test_no_host_bound_preserves_an_explicit_cli_origin_and_budget(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    captured: dict = {}

    _, records = _run(
        tmp_path, source,
        ["--budget-seconds", "5000", "--budget-started-at-unix", str(ENTRY - 900)],
        monkeypatch, captured,
    )

    assert captured["budget_started_at_unix"] == ENTRY - 900
    assert captured["budget_seconds"] == 5_000.0
    assert not (HOST_KEYS & set(_enabled(records)))


def test_unhosted_json_timeout_does_not_override_an_explicit_cli_origin(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    captured: dict = {}

    _, records = _run(
        tmp_path, source,
        ["--budget-seconds", "5000", "--budget-started-at-unix", str(ENTRY - 900)],
        monkeypatch, captured,
    )

    # Without a host ceiling the explicit CLI origin and duration stay
    # authoritative, even though the shorter JSON timeout would end sooner.
    assert captured["budget_started_at_unix"] == ENTRY - 900
    assert captured["budget_seconds"] == 5_000.0
    assert not (HOST_KEYS & set(_enabled(records)))


def test_arena_startup_time_does_not_move_the_absolute_host_deadline(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    host = ENTRY + 100
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(host))
    real_prepare = run_json.prepare_arena
    captured: dict = {}

    def consuming_prepare(*args, **kwargs):
        result = real_prepare(*args, **kwargs)
        clock.advance(10)
        return result

    monkeypatch.setattr(run_json, "prepare_arena", consuming_prepare)
    _, records = _run(
        tmp_path, source, ["--budget-seconds", "7200"], monkeypatch, captured,
    )

    reserve = finish_grace_seconds(100)
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 100 - reserve
    # Entry-anchored budget includes the setup time in the absolute deadline.
    assert captured["budget_started_at_unix"] + captured["budget_seconds"] == host - reserve
    assert _enabled(records)["hard_deadline_unix"] == host


def test_deadline_expiring_during_arena_setup_never_starts_the_controller(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(ENTRY + 5))
    real_prepare = run_json.prepare_arena
    controller_started = False

    def consuming_prepare(*args, **kwargs):
        result = real_prepare(*args, **kwargs)
        clock.advance(10)
        return result

    async def fake_controller(_options):
        nonlocal controller_started
        controller_started = True
        return BenchmarkOutcome(None, False, "budget_exhausted", "work")

    monkeypatch.setattr(run_json, "prepare_arena", consuming_prepare)
    monkeypatch.setattr(cli, "run_controller", fake_controller)
    with pytest.raises(run_json.LHArgumentError, match="expired"):
        asyncio.run(run_json.run_lh_document(
            str(source), _support(tmp_path), OneShotWriter(io.StringIO(), request_id="req-late"),
        ))
    assert controller_started is False


def test_stale_cli_origin_is_rejected_before_the_arena(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    called = False

    def unexpected(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("arena must not be prepared for an expired budget")

    monkeypatch.setattr(run_json, "prepare_arena", unexpected)
    with pytest.raises(run_json.LHArgumentError, match="expired"):
        asyncio.run(run_json.run_lh_document(
            str(source),
            [*_support(tmp_path), "--budget-seconds", "50",
             "--budget-started-at-unix", str(ENTRY - 100)],
            OneShotWriter(io.StringIO(), request_id="req-stale"),
        ))
    assert called is False


def test_expired_host_deadline_is_rejected_before_the_arena(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(ENTRY - 1))

    with pytest.raises(run_json.LHArgumentError, match="expired"):
        asyncio.run(run_json.run_lh_document(
            str(source), _support(tmp_path), OneShotWriter(io.StringIO(), request_id="req-expired"),
        ))


@pytest.mark.parametrize("raw", ["", " ", "not-a-number", "nan", "inf", "-inf", "0", "-1", "1e12", "253402300800"])
def test_invalid_host_deadline_is_a_structured_argument_error(tmp_path, clock, monkeypatch, raw):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, raw)

    with pytest.raises(run_json.LHArgumentError):
        asyncio.run(run_json.run_lh_document(
            str(source), _support(tmp_path), OneShotWriter(io.StringIO(), request_id="req-bad"),
        ))


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf", "1e999"])
def test_invalid_relative_host_timeout_is_rejected_before_the_arena(
    tmp_path, clock, monkeypatch, value,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    called = False

    def unexpected(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("arena must not be prepared for an invalid host timeout")

    monkeypatch.setattr(run_json, "prepare_arena", unexpected)
    with pytest.raises(run_json.LHArgumentError, match="positive finite"):
        asyncio.run(run_json.run_lh_document(
            str(source),
            [*_support(tmp_path), f"--host-timeout-seconds={value}"],
            OneShotWriter(io.StringIO(), request_id="req-bad-relative"),
        ))
    assert called is False


@pytest.mark.parametrize("duration", ["cli", "json"])
def test_deadline_only_keeps_an_existing_explicit_duration_without_a_caller_origin(
    tmp_path, clock, monkeypatch, duration,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600 if duration == "json" else None)
    captured: dict = {}
    args = ["--deadline-only-turns"]
    expected = 600.0
    if duration == "cli":
        args += ["--budget-seconds", "5000"]
        expected = 5_000.0

    _, records = _run(tmp_path, source, args, monkeypatch, captured)

    # At d6604e84 the entry time supplied the missing origin for these two
    # public suite-document combinations; keep both working. The fake
    # controller publishes no selection, so reaching it is the assertion.
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == expected
    assert _enabled(records)["budget_seconds"] == expected


@pytest.mark.parametrize(
    "args",
    [
        ["--deadline-only-turns"],
        ["--deadline-only-turns", "--workflow", "benchmark"],
        ["--deadline-only-turns", "--host-timeout-seconds", "10200"],
        ["--deadline-only-turns", "--budget-started-at-unix", str(ENTRY)],
    ],
    ids=["default", "workflow-default", "new-host-option", "origin-only"],
)
def test_deadline_only_without_an_explicit_duration_stays_rejected(
    tmp_path, clock, monkeypatch, args,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)

    with pytest.raises(run_json.LHArgumentError, match="explicitly supplied"):
        _run(tmp_path, source, args, monkeypatch, {})


def test_millisecond_host_epoch_is_rejected_not_projected_fifty_millennia_ahead(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, "1767225600000")

    with pytest.raises(run_json.LHArgumentError, match="representable|standard Unix epoch"):
        _run(tmp_path, source, [], monkeypatch, {})


def test_host_timeout_is_run_json_only():
    options = run_json.parse_lh_arguments(["--host-timeout-seconds", "10200"])
    assert options.host_timeout_seconds == 10_200.0
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--host-timeout-seconds", "10200"])


def _process(args: list[str], extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    code = (
        "import sys; from jiuwenswarm.channels.process_cli.main import main; "
        "sys.argv[0]='jiuwenswarm-process'; main()"
    )
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        cwd=root,
        env={**os.environ, **extra_env, "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    "value",
    ["", "1767225600000", "not-a-number", str(time.time() - 1)],
    ids=["empty", "milliseconds", "invalid", "expired"],
)
def test_process_entry_rejects_bad_host_deadline_without_starting_lh(tmp_path, value):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo)

    completed = _process(
        ["--run-json", str(source), "--lh"],
        {run_json.HOST_DEADLINE_ENV: value},
    )

    records = _records(io.StringIO(completed.stdout))
    assert completed.returncode == 2, completed.stderr
    assert not [record for record in records if record.get("event_type") == "lh.enabled"]
    final = records[-1]
    assert final["type"] == "result" and final["status"] == "failed"
    assert final["error"]["code"] == "INVALID_ARGUMENTS"


def test_process_entry_rejects_bad_relative_host_timeout_without_starting_lh(tmp_path):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo)

    completed = _process(
        ["--run-json", str(source), "--lh", "--host-timeout-seconds", "0"],
        {},
    )

    records = _records(io.StringIO(completed.stdout))
    assert completed.returncode == 2, completed.stderr
    assert not [record for record in records if record.get("event_type") == "lh.enabled"]
    assert records[-1]["error"]["code"] == "INVALID_ARGUMENTS"


def test_process_entry_rejects_an_expired_reference_doc_budget(tmp_path):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    completed = _process(
        ["--run-json", str(source), "--lh",
         "--budget-seconds", "10", "--budget-started-at-unix", "1"],
        {},
    )

    records = _records(io.StringIO(completed.stdout))
    assert completed.returncode == 2, completed.stderr
    assert not [record for record in records if record.get("event_type") == "lh.enabled"]
    assert records[-1]["error"]["code"] == "INVALID_ARGUMENTS"


def test_finished_omits_publication_when_the_helper_did_not_verify(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(tmp_path, source, [], monkeypatch, captured, _partial_outcome(tmp_path))

    finished = _finished(records)
    assert applied["publication_evidence"] == {}
    assert "publication" not in finished
    assert finished["verified_workspace_tree"] is None


def test_finished_maps_populated_publication_diagnostics_without_acceptance(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    captured: dict = {}
    applied: dict = {}
    evidence = {"selected_tree": "verified-tree", "has_task_changes": True}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied, evidence))

    _, records = _run(tmp_path, source, [], monkeypatch, captured, _partial_outcome(tmp_path))

    finished = _finished(records)
    assert applied["publication_evidence"] == evidence
    assert finished["publication"] == evidence
    assert "accepted" not in finished["publication"]
    assert finished["verified_workspace_tree"] is None
    assert finished["outcome"]["internal_failure"] is False


def _run_with(tmp_path: Path, source: Path, args: list[str], monkeypatch: pytest.MonkeyPatch,
              controller, request_id: str):
    monkeypatch.setattr(cli, "run_controller", controller)
    stream = io.StringIO()
    result = asyncio.run(run_json.run_lh_document(
        str(source), [*_support(tmp_path), *args],
        OneShotWriter(stream, request_id=request_id),
    ))
    return result, _records(stream)


def _real_partial_controller(request_id: str, *, mutate: bool, seen: dict,
                             preapply: Path | None = None):
    async def fake_controller(options):
        from jiuwenswarm.pact_core._runtime_serialization import encode
        from jiuwenswarm.pact_core.runtime import WorkRuntime

        runtime = WorkRuntime(options.workdir, worktree_root=options.output.parent / request_id)
        work = runtime.create_work(request_id=request_id, contract={
            "schema": "pact-runtime/goal-contract/v1", "goal": "Update VALUE",
            "acceptance_criteria": [{"id": "value", "text": "VALUE is 2"}], "non_goals": [],
        })
        with runtime.begin_execution(work.work_id, expected_revision=work.revision, draft=True) as handle:
            if mutate:
                (handle.workdir / "app.py").write_text("VALUE = 2\n")
                (handle.workdir / "feature.py").write_text("FEATURE = True\n")
            work = runtime.save_candidate(handle, summary="partial publication fixture")
        receipt = runtime.export_candidate(work.candidate, options.output / "exports")
        selection = options.output / "selection.json"
        selection.write_text(json.dumps({
            "work_id": work.work_id, "candidate": encode(work.candidate),
            "export": encode(receipt), "internal_accepted": False, "delivered": False,
        }))
        if preapply is not None:
            # Simulate a caller that already received the selected tree while
            # the controller was still running.
            (preapply / "app.py").write_text("VALUE = 2\n")
            (preapply / "feature.py").write_text("FEATURE = True\n")
        seen.update(budget=options.budget_seconds, tree=work.candidate.tree)
        return BenchmarkOutcome(
            selection, False, "budget_exhausted", work.work_id, candidate_available=True,
        )

    return fake_controller


def _assert_partial_outcome(finished: dict) -> None:
    outcome = finished["outcome"]
    assert outcome["internal_failure"] is False
    assert outcome["stop_reason"] == "budget_exhausted"
    assert outcome["candidate_available"] is True
    assert finished["verified_workspace_tree"] is None


def test_hosted_partial_candidate_uses_the_real_publication_handoff(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=10_800)
    host = ENTRY + 3_600
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(host))
    seen: dict = {}

    result, records = _run_with(
        tmp_path, source, [], monkeypatch,
        _real_partial_controller("real-changed", mutate=True, seen=seen),
        "req-real-host",
    )
    finished = _finished(records)

    assert result.exit_code == 0
    assert (repo / "app.py").read_text() == "VALUE = 2\n"
    assert (repo / "feature.py").read_text() == "FEATURE = True\n"
    assert seen["budget"] == 3_600 - finish_grace_seconds(3_600)
    assert set(finished["applied_files"]) == {"app.py", "feature.py"}
    _assert_partial_outcome(finished)
    report = json.loads((tmp_path / "lh-out" / "selection.json").read_text())
    assert report["internal_accepted"] is False and report["delivered"] is False
    assert finished["publication"] == {
        "selected_tree": seen["tree"], "has_task_changes": True,
    }
    assert "accepted" not in finished["publication"]


def test_hosted_partial_noop_reports_a_real_s0_no_task_change(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    baseline = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    source = _doc(tmp_path, repo, timeout=None)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(ENTRY + 3_600))
    seen: dict = {}

    result, records = _run_with(
        tmp_path, source, [], monkeypatch,
        _real_partial_controller("real-noop", mutate=False, seen=seen),
        "req-real-noop",
    )
    finished = _finished(records)

    assert result.exit_code == 0
    assert (repo / "app.py").read_text() == "VALUE = 1\n"
    assert not (repo / "feature.py").exists()
    assert finished["applied_files"] == []
    _assert_partial_outcome(finished)
    assert seen["tree"] == baseline
    assert finished["publication"] == {
        "selected_tree": baseline, "has_task_changes": False,
    }


def test_hosted_partial_idempotence_does_not_infer_no_changes_from_empty_paths(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=10_800)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(ENTRY + 3_600))
    seen: dict = {}

    result, records = _run_with(
        tmp_path, source, [], monkeypatch,
        _real_partial_controller("real-idempotent", mutate=True, seen=seen, preapply=repo),
        "req-real-idempotent",
    )
    finished = _finished(records)

    assert result.exit_code == 0
    # No patch was needed, but the selected tree genuinely differs from S0.
    assert finished["applied_files"] == []
    _assert_partial_outcome(finished)
    assert finished["publication"] == {
        "selected_tree": seen["tree"], "has_task_changes": True,
    }


def _advance_after(controller, clock: _Clock, seconds: float):
    """Return a controller whose late wall clock advance happens after return."""
    async def late(options):
        outcome = await controller(options)
        clock.advance(seconds)
        return outcome

    return late


def _fixed_outcome(outcome: BenchmarkOutcome):
    async def controller(_options):
        return outcome

    return controller


def test_unhosted_json_timeout_lets_a_late_partial_export_publish(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    seen: dict = {}

    # No host option, no inherited host epoch and no CLI model budget: the
    # JSON timeout is the controller/model clock, not a hard partial cap. The
    # controller returns its sealed partial selection only after that clock.
    result, records = _run_with(
        tmp_path, source, [], monkeypatch,
        _advance_after(
            _real_partial_controller("req-real-late-partial", mutate=True, seen=seen),
            clock, 601,
        ),
        "req-real-late-partial",
    )
    finished = _finished(records)

    assert result.exit_code == 0
    assert result.status == "completed"
    assert finished["elapsed_seconds"] == 601.0
    assert (repo / "app.py").read_text() == "VALUE = 2\n"
    assert (repo / "feature.py").read_text() == "FEATURE = True\n"
    assert set(finished["applied_files"]) == {"app.py", "feature.py"}
    _assert_partial_outcome(finished)
    assert finished["publication"] == {
        "selected_tree": seen["tree"], "has_task_changes": True,
    }
    assert "accepted" not in finished["publication"]
    report = json.loads((tmp_path / "lh-out" / "selection.json").read_text())
    assert report["internal_accepted"] is False and report["delivered"] is False


def test_unhosted_json_timeout_keeps_late_accepted_publication_denied(
    tmp_path, clock, monkeypatch, accepted_export,
):
    live, core, baseline, selection, work = accepted_export
    target = tmp_path / "accepted-target"
    shutil.copytree(live, target, ignore=shutil.ignore_patterns(".git"))
    source = _doc(tmp_path, target, timeout=600)
    monkeypatch.setattr(run_json, "prepare_arena", lambda *_args, **_kwargs: core)

    result, records = _run_with(
        tmp_path, source, [], monkeypatch,
        _advance_after(
            _fixed_outcome(
                BenchmarkOutcome(selection, False, "delivered", work, candidate_available=True)
            ),
            clock, 601,
        ),
        "req-accepted-late",
    )
    finished = _finished(records)

    assert result.exit_code == 5
    assert result.status == "failed"
    assert result.error.code == "LH_APPLY_FAILED"
    assert not (target / "greeting.txt").exists()
    assert finished["applied_files"] == []
    assert finished["verified_workspace_tree"] is None
    assert "publication" not in finished
    assert finished["apply_error"] is not None
    # The exact limit differs between the historical hard/model handoff, but
    # the accepted bytes must never be applied after the old model deadline.
    assert "publication exceeded its" in finished["apply_error"]


def test_hosted_earlier_json_timeout_denies_a_late_partial_export(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(ENTRY + 1_000))
    seen: dict = {}

    result, records = _run_with(
        tmp_path, source, [], monkeypatch,
        _advance_after(
            _real_partial_controller("req-real-host-late", mutate=True, seen=seen),
            clock, 601,
        ),
        "req-real-host-late",
    )
    finished = _finished(records)

    # The host epoch is later, so the JSON timeout is the authoritative hard
    # ceiling and remains applicable to the partial export.
    assert result.exit_code == 5
    assert result.status == "failed"
    assert result.error.code == "LH_APPLY_FAILED"
    assert (repo / "app.py").read_text() == "VALUE = 1\n"
    assert not (repo / "feature.py").exists()
    assert finished["applied_files"] == []
    assert finished["verified_workspace_tree"] is None
    assert "publication" not in finished
    assert finished["apply_error"] is not None
    assert "hard deadline" in finished["apply_error"]


def test_earlier_json_timeout_stays_the_hard_bound_under_a_later_host_epoch(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(ENTRY + 1_000))
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(tmp_path, source, [], monkeypatch, captured, _partial_outcome(tmp_path))

    reserve = finish_grace_seconds(600)
    enabled = _enabled(records)
    assert captured["budget_seconds"] == 600 - reserve
    assert enabled["budget_source"] == "run_input_timeout"
    assert enabled["hard_deadline_unix"] == ENTRY + 600
    assert enabled["hard_deadline_source"] == "run_input_timeout"
    assert enabled["host_deadline_unix"] == ENTRY + 1_000
    assert applied["deadline"] == ENTRY + 600
    assert applied["hard_deadline"] == ENTRY + 600


def test_host_timeout_caps_the_long_suite_default_without_any_json_timeout(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path, source, ["--host-timeout-seconds", "10200"], monkeypatch, captured,
        _partial_outcome(tmp_path),
    )

    reserve = finish_grace_seconds(10_200)
    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 10_200 - reserve
    assert _enabled(records)["budget_source"] == "host_timeout"
    # No explicit model budget, so the export gets the whole host window.
    assert applied["deadline"] == ENTRY + 10_200
    assert applied["hard_deadline"] == ENTRY + 10_200


def test_host_timeout_does_not_expand_the_benchmark_default(tmp_path, clock, monkeypatch):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path, source, ["--workflow", "benchmark", "--host-timeout-seconds", "10200"],
        monkeypatch, captured, _partial_outcome(tmp_path),
    )

    assert captured["budget_seconds"] == 3_600.0
    assert _enabled(records)["budget_source"] == "workflow_default"
    assert _enabled(records)["hard_deadline_unix"] == ENTRY + 10_200
    assert applied["deadline"] == ENTRY + 10_200
