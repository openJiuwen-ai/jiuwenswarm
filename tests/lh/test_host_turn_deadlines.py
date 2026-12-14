"""Compatibility tests for host deadlines and deadline-only turn timeouts."""

from __future__ import annotations

import io

import pytest

from jiuwenswarm.channels.process_cli import machine_entry
from jiuwenswarm.lh import cli, run_json
from test_run_json_host_budget import (
    ENTRY,
    HOST_KEYS,
    _doc,
    _enabled,
    _fake_apply,
    _partial_outcome,
    _records,
    _repo,
    _run,
    _support,
)


@pytest.fixture(autouse=True)
def _no_inherited_host_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(run_json.HOST_DEADLINE_ENV, raising=False)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_json.time, "time", lambda: ENTRY)


def _run_with_factory(tmp_path, source, args, monkeypatch):
    captured: dict = {}
    real_factory = cli.arguments_from_namespace

    def capture(options):
        arguments = real_factory(options)
        captured["factory_budget_seconds"] = arguments.budget_seconds
        captured["factory_turn_timeout_seconds"] = arguments.turn_timeout_seconds
        captured["factory_deadline_only_budget_seconds"] = arguments.deadline_only_budget_seconds
        return arguments

    monkeypatch.setattr(cli, "arguments_from_namespace", capture)
    result, records = _run(tmp_path, source, args, monkeypatch, captured)
    return result, records, captured


def _run_failure(source, args, monkeypatch):
    stream = io.StringIO()
    called = False

    def unexpected(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("arena must not be prepared for an invalid turn timeout")

    monkeypatch.setattr(run_json, "prepare_arena", unexpected)
    monkeypatch.setattr(
        machine_entry,
        "protocol_stdout",
        lambda: _ProtocolStream(stream),
    )
    code = run_json.execute_lh_run_json(str(source), args)
    return code, _records(stream), called


class _ProtocolStream:
    def __init__(self, stream: io.StringIO) -> None:
        self.stream = stream

    def __enter__(self) -> io.StringIO:
        return self.stream

    def __exit__(self, *_exc) -> bool:
        return False


def test_unhosted_explicit_cli_budget_still_wins_over_a_short_json_timeout(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path,
        source,
        ["--budget-seconds", "7200", "--budget-started-at-unix", str(ENTRY - 900)],
        monkeypatch,
        captured,
        _partial_outcome(tmp_path),
    )

    assert captured["budget_started_at_unix"] == ENTRY - 900
    assert captured["budget_seconds"] == 7_200.0
    assert not (HOST_KEYS & set(_enabled(records)))
    # The JSON timeout is not an independent delivery cap in this mode.
    assert applied["deadline"] == ENTRY - 900 + 7_200
    assert applied["hard_deadline"] is None


def test_the_same_input_with_a_host_is_still_bounded_by_the_short_json_timeout(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=600)
    captured: dict = {}
    applied: dict = {}
    monkeypatch.setattr(run_json, "apply_candidate", _fake_apply(applied))

    _, records = _run(
        tmp_path,
        source,
        [
            "--budget-seconds", "7200",
            "--budget-started-at-unix", str(ENTRY - 900),
            "--host-timeout-seconds", "10200",
        ],
        monkeypatch,
        captured,
        _partial_outcome(tmp_path),
    )

    assert captured["budget_started_at_unix"] == ENTRY
    assert captured["budget_seconds"] == 570.0
    enabled = _enabled(records)
    assert enabled["budget_source"] == "run_input_timeout"
    assert enabled["hard_deadline_unix"] == ENTRY + 600
    assert enabled["host_deadline_unix"] == ENTRY + 10_200
    assert applied["deadline"] == ENTRY + 600
    assert applied["hard_deadline"] == ENTRY + 600


def test_json_only_unhosted_entry_keeps_its_implicit_long_budget(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=10_800)
    captured: dict = {}

    _, records = _run(
        tmp_path, source, ["--workflow", "benchmark"], monkeypatch, captured,
    )

    assert captured["budget_seconds"] == 10_800.0
    assert captured["budget_started_at_unix"] == ENTRY
    assert not (HOST_KEYS & set(_enabled(records)))


@pytest.mark.parametrize("duration_source", ["cli", "json"])
def test_deadline_only_matching_fractional_seconds_survive_the_epoch_roundtrip(
    tmp_path, clock, monkeypatch, duration_source,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=9000.1 if duration_source == "json" else None)
    args = ["--deadline-only-turns", "--turn-timeout", "9000.1"]
    if duration_source == "cli":
        args += ["--budget-seconds", "9000.1"]

    _, _, captured = _run_with_factory(
        tmp_path,
        source,
        args,
        monkeypatch,
    )

    assert captured["budget_seconds"] == 9000.1
    assert captured["factory_budget_seconds"] == 9000.1
    assert captured["factory_turn_timeout_seconds"] == 9000.1
    assert captured["factory_deadline_only_budget_seconds"] == 9000.1


def test_deadline_only_host_10560_reaches_the_factory_with_the_10530_budget(
    tmp_path, clock, monkeypatch,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)

    _, records, captured = _run_with_factory(
        tmp_path,
        source,
        [
            "--deadline-only-turns",
            "--budget-seconds", "10800",
            "--turn-timeout", "10800",
            "--host-timeout-seconds", "10560",
        ],
        monkeypatch,
    )

    assert captured["budget_seconds"] == 10_530.0
    assert _enabled(records)["hard_deadline_unix"] == ENTRY + 10_560
    assert captured["factory_budget_seconds"] == 10_530.0
    assert captured["factory_turn_timeout_seconds"] == 10_530.0
    assert captured["factory_deadline_only_budget_seconds"] == 10_530.0


@pytest.mark.parametrize("turn_timeout", ["10799", "10530"])
def test_deadline_only_turn_timeout_mismatch_is_structured_exit_2_before_the_arena(
    tmp_path, clock, monkeypatch, turn_timeout,
):
    repo = _repo(tmp_path)
    source = _doc(tmp_path, repo, timeout=None)

    code, records, called = _run_failure(
        source,
        [
            *_support(tmp_path),
            "--deadline-only-turns",
            "--budget-seconds", "10800",
            "--turn-timeout", turn_timeout,
            "--host-timeout-seconds", "10560",
        ],
        monkeypatch,
    )

    assert code == 2
    assert called is False
    assert not [record for record in records if record.get("event_type") == "lh.enabled"]
    final = records[-1]
    assert final["type"] == "result"
    assert final["status"] == "failed"
    assert final["exit_code"] == 2
    assert final["error"]["code"] == "INVALID_ARGUMENTS"
    assert "deadline-only role timeout" in final["error"]["message"]
