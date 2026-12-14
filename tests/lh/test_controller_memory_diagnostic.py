"""Regression tests for the bounded controller-memory refusal diagnostic.

The JSONL tests drive the real ``run_lh_document`` path and reuse the small
repository/run-document helpers from ``test_lh_run_json.py`` so the event shape,
outcome keys and exit path stay the ones the adapter actually emits.
"""

from __future__ import annotations

import asyncio
import io
import json
import runpy
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.channels.process_cli.machine_io import OneShotWriter
from jiuwenswarm.lh import cli, memory_guard, run_json
from jiuwenswarm.lh.checkpoint_guard import (
    CONTROLLER_MEMORY_SCOPE,
    CONTROLLER_MEMORY_STAGES,
    ControllerMemoryPressure,
    check_controller_memory,
    controller_memory_diagnostic,
    prepare_checkpoint,
    sanitize_controller_memory_diagnostic,
)
from jiuwenswarm.lh.controller import BenchmarkOutcome, LongHorizonBenchmark
from jiuwenswarm.lh.memory_guard import (
    CHECKPOINT_SCHEMA,
    MemoryBudget,
    SCHEMA,
    memory_budget,
)

_FIXTURES = runpy.run_path(str(Path(__file__).with_name("test_lh_run_json.py")))
_KEYS = _FIXTURES["_OUTCOME_KEYS"]
GIB = 1024 * 1024 * 1024
PRESSURE_KIND = "long-horizon/controller-memory-pressure/v1"
_PUBLIC_KEYS = frozenset(
    {
        "scope",
        "stage",
        "usage_basis",
        "limit_bytes",
        "current_bytes",
        "effective_bytes",
        "reserve_bytes",
        "threshold_bytes",
    }
)


def _cgroup(root: Path, *, maximum: int = 16 * GIB, current: int = 15 * GIB) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "memory.max").write_text(str(maximum) + "\n")
    (root / "memory.current").write_text(str(current) + "\n")
    (root / "memory.stat").write_text(
        "anon 0\nfile 0\nfile_dirty 0\nfile_writeback 0\ninactive_file 0\nshmem 0\n"
    )
    return root


def _proc(path: Path, relative: str = "/") -> Path:
    path.write_text("0::" + relative + "\n")
    return path


def _budget(root: Path, tmp_path: Path, *, reserve: int = 2 * GIB) -> MemoryBudget:
    return memory_budget(
        cgroup_root=root,
        proc_file=_proc(tmp_path / "self.cgroup"),
        environ={},
        reserve_bytes=reserve,
    )


def _private_record(
    *,
    stage: str = "save_candidate_before",
    limit: int = 16 * GIB,
    current: int = 15 * GIB,
    effective: int = 15 * GIB,
    reserve: int = 2 * GIB,
    threshold: int | None = None,
    usage_basis: str = "memory.stat",
) -> dict[str, object]:
    return {
        "schema": CHECKPOINT_SCHEMA,
        "created_at_unix": 1234567900.25,
        "kind": PRESSURE_KIND,
        "stage": stage,
        "pid": 424242,
        "memory": {
            "schema": SCHEMA,
            "cgroup": "/private/SENTINEL-cgroup-path",
            "usage_cgroup": "/private/SENTINEL-usage-path",
            "limit_bytes": limit,
            "current_bytes": current,
            "effective_bytes": effective,
            "usage_basis": usage_basis,
            "reserve_bytes": reserve,
            "threshold_bytes": max(0, limit - reserve) if threshold is None else threshold,
            "degraded": False,
            "degraded_reason": None,
            "at_pressure": True,
            "pressure_assessable": True,
            "pressure_unavailable_reason": None,
            "oom_group_records": [{"role": "current", "value": 0}],
        },
        "reason": "controller_effective_memory_pressure",
        "action": "refuse_candidate_and_use_existing_fallback_delivery",
        "sha256": "SENTINEL-native-digest",
    }


def _expected(**overrides) -> dict[str, object]:
    record = _private_record(**overrides)
    memory = record["memory"]
    return {
        "scope": CONTROLLER_MEMORY_SCOPE,
        "stage": record["stage"],
        "usage_basis": memory["usage_basis"],
        "limit_bytes": memory["limit_bytes"],
        "current_bytes": memory["current_bytes"],
        "effective_bytes": memory["effective_bytes"],
        "reserve_bytes": memory["reserve_bytes"],
        "threshold_bytes": memory["threshold_bytes"],
    }


def _caught(record: dict[str, object]) -> ControllerMemoryPressure:
    return ControllerMemoryPressure(Path("/private/SENTINEL-evidence.json"), record)


def _read_count(monkeypatch, calls: list[Path]):
    real = memory_guard.read_cgroup_memory_usage

    def counted(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(memory_guard, "read_cgroup_memory_usage", counted)
    return counted


def test_observed_snapshot_does_not_refresh_but_public_snapshot_does(tmp_path, monkeypatch):
    root = _cgroup(tmp_path / "cgroup", current=15 * GIB)
    budget = _budget(root, tmp_path)
    calls: list[Path] = []
    _read_count(monkeypatch, calls)

    observed = budget.observe()
    assert len(calls) == 1
    (root / "memory.current").write_text(str(1 * GIB))
    frozen = observed.snapshot_observed()
    assert len(calls) == 1
    assert frozen["current_bytes"] == 15 * GIB
    assert frozen["effective_bytes"] == 15 * GIB

    refreshed = observed.snapshot()
    assert len(calls) == 2
    assert refreshed["current_bytes"] == 1 * GIB
    assert refreshed["effective_bytes"] == 1 * GIB


@pytest.mark.parametrize(
    ("first", "second", "refused"),
    [(15 * GIB, 1 * GIB, True), (1 * GIB, 15 * GIB, False)],
    ids=["high-then-low", "low-then-high"],
)
def test_guard_uses_exactly_one_observed_sample_for_decision_and_record(
    tmp_path, monkeypatch, first, second, refused
):
    root = _cgroup(tmp_path / "cgroup", current=first)
    budget = _budget(root, tmp_path)
    real = memory_guard.read_cgroup_memory_usage
    calls: list[Path] = []

    def counted(path):
        calls.append(path)
        value = real(path)
        if len(calls) == 1:
            (root / "memory.current").write_text(str(second))
        return value

    monkeypatch.setattr(memory_guard, "read_cgroup_memory_usage", counted)
    evidence = tmp_path / "evidence"

    if refused:
        with pytest.raises(ControllerMemoryPressure) as caught:
            check_controller_memory(evidence, stage="save_candidate_before", budget=budget)
        assert len(calls) == 1
        record = caught.value.snapshot
        assert record["memory"]["current_bytes"] == first
        assert record["memory"]["effective_bytes"] == first
        assert record["memory"]["threshold_bytes"] == 14 * GIB
        assert caught.value.memory_snapshot == record["memory"]
        assert controller_memory_diagnostic(caught.value) == {
            **_expected(stage="save_candidate_before"),
            "current_bytes": first,
            "effective_bytes": first,
        }
    else:
        assert check_controller_memory(evidence, stage="save_candidate_before", budget=budget) is None
        assert len(calls) == 1
        assert not (evidence / "controller-memory-checkpoint.json").exists()


def test_guard_budget_none_observes_discovery_then_decision(tmp_path, monkeypatch):
    root = _cgroup(tmp_path / "cgroup", current=1 * GIB)
    real = memory_guard.read_cgroup_memory_usage
    calls: list[Path] = []

    def counted(path):
        calls.append(path)
        value = real(path)
        if len(calls) == 1:
            (root / "memory.current").write_text(str(15 * GIB))
        return value

    monkeypatch.setattr(memory_guard, "read_cgroup_memory_usage", counted)
    monkeypatch.setenv("LONG_HORIZON_MEMORY_MAX_BYTES", str(16 * GIB))
    monkeypatch.setenv("LONG_HORIZON_MEMORY_RESERVE_BYTES", str(2 * GIB))
    monkeypatch.setenv("LONG_HORIZON_MEMORY_CGROUP", str(root))

    with pytest.raises(ControllerMemoryPressure) as caught:
        check_controller_memory(tmp_path / "evidence", stage="core_checkpoint_before")

    # One discovery read creates the environment budget; one decision read is
    # shared by the gate and the persisted private record.
    assert len(calls) == 2
    assert caught.value.snapshot["memory"]["current_bytes"] == 15 * GIB
    assert caught.value.snapshot["memory"]["effective_bytes"] == 15 * GIB


def test_duck_typed_budget_keeps_its_snapshot_contract(tmp_path):
    calls = {"observe": 0, "snapshot": 0}

    class FakeBudget:
        def observe(self):
            calls["observe"] += 1
            return self

        def pressure_state(self):
            return {"assessable": True, "at_pressure": True, "reason": None}

        def snapshot(self):
            calls["snapshot"] += 1
            return {
                "schema": SCHEMA,
                "limit_bytes": 16 * GIB,
                "current_bytes": 15 * GIB,
                "effective_bytes": 15 * GIB,
                "reserve_bytes": 2 * GIB,
                "threshold_bytes": 14 * GIB,
                "usage_basis": "memory.stat",
                "degraded": False,
                "at_pressure": True,
                "pressure_assessable": True,
            }

    with pytest.raises(ControllerMemoryPressure):
        check_controller_memory(tmp_path / "evidence", stage="save_candidate_after", budget=FakeBudget())
    assert calls == {"observe": 1, "snapshot": 1}


def test_unused_and_degraded_guards_do_not_emit_pressure(tmp_path, monkeypatch):
    unused = MemoryBudget(limit_bytes=None)
    assert check_controller_memory(
        tmp_path / "unused", stage="core_checkpoint_before", budget=unused
    ) is None

    root = _cgroup(tmp_path / "degraded", current=15 * GIB)
    (root / "memory.max").write_text("max\n")
    monkeypatch.setenv("LONG_HORIZON_MEMORY_MAX_BYTES", str(16 * GIB))
    monkeypatch.setenv("LONG_HORIZON_MEMORY_RESERVE_BYTES", str(2 * GIB))
    monkeypatch.setenv("LONG_HORIZON_MEMORY_CGROUP", str(root))
    evidence = tmp_path / "degraded-evidence"
    assert check_controller_memory(evidence, stage="save_candidate_after") is None
    degraded = json.loads((evidence / "controller-memory-degraded.json").read_text())
    assert degraded["memory"]["pressure_assessable"] is False
    assert degraded["reason"] == "memory_max_unavailable"
    assert not (evidence / "controller-memory-checkpoint.json").exists()


def test_documented_stages_and_default_prepare_checkpoint_stage(tmp_path):
    assert CONTROLLER_MEMORY_STAGES == {
        "save_candidate_before",
        "core_checkpoint_before",
        "save_candidate_after",
        "checkpoint_before",
    }
    workspace = _FIXTURES["_repo"](tmp_path)
    root = _cgroup(tmp_path / "cgroup", current=15 * GIB)
    with pytest.raises(ControllerMemoryPressure) as caught:
        prepare_checkpoint(workspace, tmp_path / "evidence", budget=_budget(root, tmp_path))
    assert caught.value.snapshot["stage"] == "checkpoint_before"
    assert controller_memory_diagnostic(caught.value)["stage"] == "checkpoint_before"


def test_private_record_projects_only_the_eight_closed_public_fields():
    diagnostic = controller_memory_diagnostic(_caught(_private_record()))
    assert diagnostic == _expected()
    assert set(diagnostic) == _PUBLIC_KEYS
    assert "schema" not in diagnostic and "kind" not in diagnostic
    wire = json.dumps(diagnostic)
    for sentinel in ("SENTINEL-cgroup-path", "SENTINEL-usage-path", "SENTINEL-native-digest", "/private"):
        assert sentinel not in wire
    assert sanitize_controller_memory_diagnostic(diagnostic) == diagnostic
    # The evidence path is never read: extraction works after it disappears.
    assert not Path("/private/SENTINEL-evidence.json").exists()

    above = _private_record(current=10 * GIB, effective=15 * GIB)
    assert controller_memory_diagnostic(_caught(above))["effective_bytes"] == 15 * GIB
    zero = controller_memory_diagnostic(
        _caught(_private_record(limit=2 * GIB, reserve=2 * GIB, current=0, effective=0))
    )
    assert zero["threshold_bytes"] == 0 and zero["effective_bytes"] == 0

    extra = _private_record()
    extra["extra"] = "SENTINEL-private-extra"
    extra["memory"]["native_record"] = {"path": "SENTINEL-native-extra"}
    extra_diagnostic = controller_memory_diagnostic(_caught(extra))
    assert set(extra_diagnostic) == _PUBLIC_KEYS
    assert "SENTINEL" not in json.dumps(extra_diagnostic)
    bad_public = [
        {**extra_diagnostic, "extra": "SENTINEL"},
        {**extra_diagnostic, "schema": CHECKPOINT_SCHEMA},
        {**extra_diagnostic, "kind": PRESSURE_KIND},
        {**extra_diagnostic, "limit_bytes": True},
        {**extra_diagnostic, "limit_bytes": "1"},
    ]
    assert all(sanitize_controller_memory_diagnostic(value) is None for value in bad_public)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda record: record.__setitem__("schema", "other"),
        lambda record: record.__setitem__("kind", "other"),
        lambda record: record.__setitem__("stage", "unknown_stage"),
        lambda record: record["memory"].__setitem__("schema", "other"),
        lambda record: record["memory"].__setitem__("at_pressure", False),
        lambda record: record["memory"].__setitem__("pressure_assessable", False),
        lambda record: record["memory"].__setitem__("degraded", True),
        lambda record: record["memory"].__setitem__("usage_basis", "other"),
        lambda record: record["memory"].__setitem__("limit_bytes", 0),
        lambda record: record["memory"].__setitem__("limit_bytes", True),
        lambda record: record["memory"].__setitem__("current_bytes", 1.0),
        lambda record: record["memory"].__setitem__("effective_bytes", "15"),
        lambda record: record["memory"].__setitem__("reserve_bytes", -1),
        lambda record: record["memory"].__setitem__("threshold_bytes", 13 * GIB),
        lambda record: record["memory"].__setitem__("effective_bytes", 13 * GIB),
        lambda record: record["memory"].pop("current_bytes"),
        lambda record: record["memory"].pop("threshold_bytes"),
        lambda record: record.pop("memory"),
    ],
    ids=[
        "record-schema",
        "record-kind",
        "stage",
        "memory-schema",
        "not-pressure",
        "not-assessable",
        "degraded",
        "usage-basis",
        "zero-limit",
        "bool-limit",
        "float-current",
        "string-effective",
        "negative-reserve",
        "threshold-mismatch",
        "effective-below-threshold",
        "missing-current",
        "missing-threshold",
        "missing-memory",
    ],
)
def test_malformed_or_inconsistent_private_record_omits_whole_diagnostic(mutate):
    record = _private_record()
    mutate(record)
    assert controller_memory_diagnostic(_caught(record)) is None


def test_hostile_caught_record_cannot_raise_or_leak():
    class HostileSnapshot(ControllerMemoryPressure):
        def __init__(self):
            RuntimeError.__init__(self, "SENTINEL-hostile")

        @property
        def snapshot(self):
            raise RuntimeError("SENTINEL-hostile")

    assert controller_memory_diagnostic(HostileSnapshot()) is None

    class HostileDict(dict):
        def __deepcopy__(self, memo):
            raise RuntimeError("SENTINEL-deepcopy")

        def get(self, key, default=None):
            raise RuntimeError("SENTINEL-get")

    class HostileRecord(ControllerMemoryPressure):
        def __init__(self):
            RuntimeError.__init__(self, "SENTINEL-hostile")

        @property
        def snapshot(self):
            return HostileDict()

    class HostileIntermediate:
        def __deepcopy__(self, memo):
            raise RuntimeError("SENTINEL-intermediate-deepcopy")

    assert controller_memory_diagnostic(HostileRecord()) is None
    assert sanitize_controller_memory_diagnostic(HostileDict()) is None
    assert sanitize_controller_memory_diagnostic(HostileIntermediate()) is None


def _run_finished(tmp_path, monkeypatch, outcome, *, host_ceiling: bool):
    repo = _FIXTURES["_repo"](tmp_path)
    source = _FIXTURES["_run_doc"](tmp_path, repo)
    if host_ceiling:
        monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(time.time() + 3600))
    else:
        monkeypatch.delenv(run_json.HOST_DEADLINE_ENV, raising=False)

    async def fake_controller(options):
        return outcome

    monkeypatch.setattr(cli, "run_controller", fake_controller)
    stream = io.StringIO()
    result = asyncio.run(
        run_json.run_lh_document(
            str(source),
            _FIXTURES["_support"](tmp_path),
            OneShotWriter(stream, request_id="req-controller-memory"),
        )
    )
    finished = next(
        record["payload"]
        for record in _FIXTURES["_records"](stream)
        if record.get("type") == "event" and record.get("event_type") == "lh.finished"
    )
    return finished, result, stream.getvalue()


def test_hosted_finished_emits_exact_memory_pressure_field(tmp_path, monkeypatch):
    block = _expected()
    finished, result, wire = _run_finished(
        tmp_path,
        monkeypatch,
        BenchmarkOutcome(None, True, "memory_pressure", "work-memory", controller_memory_diagnostic=block),
        host_ceiling=True,
    )
    assert finished["memory_pressure"] == block
    assert set(finished["memory_pressure"]) == _PUBLIC_KEYS
    assert "schema" not in finished["memory_pressure"]
    assert "kind" not in finished["memory_pressure"]
    assert "controller_memory" not in finished
    assert "controller_memory_diagnostic" not in finished["outcome"]
    assert set(finished["outcome"]) == _KEYS
    assert result.exit_code == 1
    assert "SENTINEL" not in wire


@pytest.mark.parametrize(
    ("host_ceiling", "internal_failure", "stop_reason"),
    [
        (False, True, "memory_pressure"),
        (True, True, "delivered"),
        (True, True, "runtime_error"),
        (True, True, "budget_exhausted"),
        (True, True, "worker_memory_pressure"),
        (True, False, "memory_pressure"),
    ],
    ids=["unhosted", "delivered", "runtime-error", "budget", "worker-pressure", "not-internal"],
)
def test_memory_pressure_is_omitted_when_not_the_hosted_terminal_failure(
    tmp_path, monkeypatch, host_ceiling, internal_failure, stop_reason
):
    block = _expected()
    finished, _, _ = _run_finished(
        tmp_path,
        monkeypatch,
        BenchmarkOutcome(
            None,
            internal_failure,
            stop_reason,
            "work-other",
            controller_memory_diagnostic=block,
        ),
        host_ceiling=host_ceiling,
    )
    assert "memory_pressure" not in finished
    assert "controller_memory" not in finished
    assert set(finished["outcome"]) == _KEYS


class _CopyRaisingDiagnostic:
    def __deepcopy__(self, memo):
        raise RuntimeError("SENTINEL-deepcopy")


@pytest.mark.parametrize(
    "bad",
    [
        {**_expected(), "extra": "SENTINEL-extra"},
        {**_expected(), "limit_bytes": True},
        {**_expected(), "effective_bytes": 1},
        _expected() | {"stage": "unknown"},
        _CopyRaisingDiagnostic(),
    ],
    ids=["extra-field", "bool", "below-threshold", "unknown-stage", "hostile-object"],
)
def test_malformed_intermediate_record_never_leaks(tmp_path, monkeypatch, bad):
    finished, result, wire = _run_finished(
        tmp_path,
        monkeypatch,
        BenchmarkOutcome(None, True, "memory_pressure", "work-memory", controller_memory_diagnostic=bad),
        host_ceiling=True,
    )
    assert "memory_pressure" not in finished
    assert "controller_memory" not in finished
    assert "SENTINEL" not in wire
    assert set(finished["outcome"]) == _KEYS
    assert result.exit_code == 1


@pytest.mark.parametrize("value", [_expected(), _CopyRaisingDiagnostic()], ids=["valid", "hostile"])
def test_direct_cli_keeps_the_original_outcome_shape(monkeypatch, capsys, value):
    async def fake_controller(options):
        return BenchmarkOutcome(
            None,
            True,
            "memory_pressure",
            "work-memory",
            controller_memory_diagnostic=value,
        )

    monkeypatch.setattr(cli, "run_controller", fake_controller)
    code = asyncio.run(cli.run_command(SimpleNamespace()))
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert set(payload) == _KEYS
    assert "controller_memory_diagnostic" not in payload
    assert "SENTINEL" not in json.dumps(payload)


@pytest.fixture
def benchmark_factory(tmp_path, git_repo_factory):
    def make(**changes):
        from test_suite_flow import plugin as suite_plugin, trial

        return LongHorizonBenchmark(
            replace(trial(tmp_path, git_repo_factory), **changes),
            plugin=suite_plugin([]),
        )

    return make


def _raise_pressure(monkeypatch, benchmark, record=None, *, hostile=None):
    record = _private_record() if record is None else record

    async def refuse(runtime, output):
        raise hostile if hostile is not None else _caught(record)

    monkeypatch.setattr(benchmark, "_execute_with_finish_boundary", refuse)
    return record


def _publish_selection(benchmark, selection: Path, *, mutate=None):
    def publish(runtime, output, frozen):
        if mutate is not None:
            mutate(benchmark)
        return selection

    benchmark._publish = publish
    benchmark._candidate_available = True


@pytest.mark.asyncio
async def test_controller_binds_the_typed_record_to_the_final_memory_failure(
    benchmark_factory, tmp_path, monkeypatch
):
    benchmark = benchmark_factory()
    record = _raise_pressure(monkeypatch, benchmark)
    selection = tmp_path / "selection.json"
    selection.write_text('{"sealed": true}')
    _publish_selection(benchmark, selection)

    outcome = await benchmark.run()

    assert outcome.selection == selection and selection.read_text() == '{"sealed": true}'
    assert outcome.internal_failure is True and outcome.stop_reason == "memory_pressure"
    assert outcome.controller_memory_diagnostic == controller_memory_diagnostic(_caught(record))
    assert cli.outcome_exit_code(outcome) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["stop-reason", "stale-failure", "same-reason"])
async def test_controller_omits_the_record_when_a_different_final_failure_wins(
    benchmark_factory, tmp_path, monkeypatch, replacement
):
    benchmark = benchmark_factory()
    _raise_pressure(monkeypatch, benchmark)

    def mutate(controller):
        if replacement == "stop-reason":
            controller._invocation.stop_reason = "budget_exhausted"
        elif replacement == "stale-failure":
            controller._invocation.stop_reason = "delivered"
        else:
            controller._invocation.failure = {
                "type": "Replacement",
                "reason": "memory_pressure",
                "detail": "SENTINEL-replacement",
            }

    selection = tmp_path / "selection.json"
    selection.write_text("{}")
    _publish_selection(benchmark, selection, mutate=mutate)
    outcome = await benchmark.run()

    assert outcome.internal_failure is True
    assert outcome.controller_memory_diagnostic is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["join-timeout", "external-live"])
async def test_secondary_return_paths_keep_the_typed_record(
    benchmark_factory, tmp_path, monkeypatch, mode
):
    changes = {"external_live_workdir": tmp_path / "live"} if mode == "external-live" else {}
    benchmark = benchmark_factory(**changes)
    record = _private_record()

    async def refuse(runtime, output):
        if mode == "join-timeout":
            benchmark._join_timed_out = True
        raise _caught(record)

    monkeypatch.setattr(benchmark, "_execute_with_finish_boundary", refuse)
    outcome = await benchmark.run()
    assert outcome.selection is None and outcome.internal_failure is True
    assert outcome.stop_reason == "memory_pressure"
    assert outcome.controller_memory_diagnostic == controller_memory_diagnostic(_caught(record))


@pytest.mark.asyncio
@pytest.mark.parametrize("hostile", [False, True], ids=["valid", "hostile-snapshot"])
async def test_typed_failure_still_delivers_the_prior_selection(
    benchmark_factory, tmp_path, monkeypatch, hostile
):
    class HostileSnapshot(ControllerMemoryPressure):
        def __init__(self):
            RuntimeError.__init__(self, "SENTINEL-hostile-caught")

        @property
        def snapshot(self):
            raise RuntimeError("SENTINEL-hostile-caught")

    benchmark = benchmark_factory()
    record = _private_record()
    _raise_pressure(monkeypatch, benchmark, hostile=HostileSnapshot() if hostile else None)
    selection = tmp_path / "selection.json"
    selection.write_text('{"sealed": true}')
    _publish_selection(benchmark, selection)

    outcome = await benchmark.run()

    assert outcome.selection == selection and selection.read_text() == '{"sealed": true}'
    assert outcome.internal_failure is True and outcome.stop_reason == "memory_pressure"
    expected = None if hostile else controller_memory_diagnostic(_caught(record))
    assert outcome.controller_memory_diagnostic == expected
    assert cli.outcome_exit_code(outcome) == 3


def test_real_guard_refusal_reaches_the_hosted_event(benchmark_factory, tmp_path, monkeypatch):
    root = _cgroup(tmp_path / "cgroup", current=15 * GIB)
    budget = _budget(root, tmp_path)
    evidence = tmp_path / "evidence"
    calls: list[Path] = []
    real = memory_guard.read_cgroup_memory_usage

    def counted(path):
        calls.append(path)
        return real(path)

    monkeypatch.setattr(memory_guard, "read_cgroup_memory_usage", counted)
    benchmark = benchmark_factory()

    async def refuse(runtime, output):
        check_controller_memory(evidence, stage="save_candidate_before", budget=budget)

    monkeypatch.setattr(benchmark, "_execute_with_finish_boundary", refuse)
    sentinel = tmp_path / "real-selection.json"
    sentinel.write_text('{"sealed": true}')
    _publish_selection(benchmark, sentinel)
    # The projection test does not need to apply this synthetic selection; the
    # controller-level test above covers the delivered-fallback path.
    benchmark._candidate_available = False

    repo_parent = tmp_path / "caller"
    repo_parent.mkdir()
    repo = _FIXTURES["_repo"](repo_parent)
    source = _FIXTURES["_run_doc"](tmp_path, repo)
    monkeypatch.setenv(run_json.HOST_DEADLINE_ENV, str(time.time() + 3600))

    async def real_controller(options):
        return await benchmark.run()

    monkeypatch.setattr(cli, "run_controller", real_controller)
    stream = io.StringIO()
    result = asyncio.run(
        run_json.run_lh_document(
            str(source),
            _FIXTURES["_support"](tmp_path),
            OneShotWriter(stream, request_id="req-real-controller-memory"),
        )
    )
    finished = next(
        record["payload"]
        for record in _FIXTURES["_records"](stream)
        if record.get("type") == "event" and record.get("event_type") == "lh.finished"
    )

    assert len(calls) == 1
    assert result.exit_code == 3
    assert finished["apply_error"] is None
    assert finished["outcome"]["selection"] == str(sentinel)
    block = finished["memory_pressure"]
    assert set(block) == _PUBLIC_KEYS
    assert block == {
        "scope": CONTROLLER_MEMORY_SCOPE,
        "stage": "save_candidate_before",
        "usage_basis": "memory.stat",
        "limit_bytes": 16 * GIB,
        "current_bytes": 15 * GIB,
        "effective_bytes": 15 * GIB,
        "reserve_bytes": 2 * GIB,
        "threshold_bytes": 14 * GIB,
    }
    assert "controller_memory" not in finished
    private = json.loads((evidence / "controller-memory-checkpoint.json").read_text())
    for field in ("limit_bytes", "current_bytes", "effective_bytes", "reserve_bytes", "threshold_bytes"):
        assert block[field] == private["memory"][field]
    wire = json.dumps(block)
    assert str(root) not in wire and "/private" not in wire
    assert "SENTINEL" not in wire
