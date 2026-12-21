# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host binding of Long Horizon runs: args, config, digest gate, controller, lock."""

from __future__ import annotations

import hashlib
import json
import shutil
from importlib.resources import files
from types import SimpleNamespace

import pytest
import yaml
from openjiuwen.agent_teams.runtime.background_task_controller import SwarmflowRunHandle

from jiuwenswarm.long_horizon.errors import LongHorizonHostError
from jiuwenswarm.long_horizon.host import locks
from jiuwenswarm.long_horizon.host.context import (
    LongHorizonConfig,
    current_run,
    parse_run_args,
    require_run,
)
from jiuwenswarm.long_horizon.host.controller import (
    LongHorizonAwareController, build_run_context, last_unbound_at, record_unbound,
)
from jiuwenswarm.long_horizon.host.trust import _PUBLISHED_WORKFLOW, is_published_workflow


def _handle(tmp_path, *, script=None, run_id="run-1", extra=None, config=None, project=True, args=None):
    project_dir = tmp_path / "proj"
    project_dir.mkdir(exist_ok=True)
    build_context = SimpleNamespace(
        config=config if config is not None else {},
        project_dir=str(project_dir) if project else None,
        team_ws_root=str(tmp_path / "team"),
        session_id="sess-1",
    )
    inputs = {
        "script_path": str(script or _PUBLISHED_WORKFLOW),
        "args": args if args is not None else json.dumps({"task": "add a flag", "time_budget_minutes": 30}),
    }
    inputs.update(extra or {})
    return SwarmflowRunHandle(
        task_id="task-1", run_id=run_id, abort_event=None, backend=None,
        native=SimpleNamespace(build_context=build_context), inputs=inputs, session_id="sess-1",
    )


@pytest.mark.parametrize(("ended", "on_time"), [(1899.0, True), (1900.0, True), (1900.1, False), (99.0, None)])
def test_lifecycle_records_real_registration_and_elapsed_time(tmp_path, ended, on_time):
    context = build_run_context(_handle(tmp_path, args={
        "task": "add a flag", "time_budget_minutes": 30, "within_deadline": True,
        "workflow_sha256": "fake", "session_id": "foreign", "run_id": "foreign",
    }), now=100.0)
    record_unbound(context, now=ended)
    path = context.artifacts_root / "records" / "lifecycle.json"
    row, = json.loads(path.read_text(encoding="utf-8"))
    assert row["session_id"] == "sess-1" and row["run_id"] == "run-1"
    assert row["workflow_sha256"] == hashlib.sha256(_PUBLISHED_WORKFLOW.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    assert row["task_sha256"] == hashlib.sha256(b"add a flag").hexdigest()
    assert row["bound_at"] == 100.0 and row["deadline_unix"] == 1900.0
    assert row["unbound_at"] == last_unbound_at(context.artifacts_root) == ended
    assert row["within_deadline"] is on_time
    assert "accepted" not in row and "completed" not in row


def test_parse_run_args_accepts_json_mapping_and_plain_text():
    parsed = parse_run_args('{"task": " fix it ", "time_budget_minutes": 45, "notes": "n"}')
    assert (parsed.task, parsed.time_budget_minutes, parsed.notes) == ("fix it", 45.0, "n")
    assert parse_run_args("just do it").task == "just do it"
    assert parse_run_args({"task": "x", "time_budget_minutes": -1}).time_budget_minutes is None
    assert parse_run_args('{"task": 1}').task == ""
    assert parse_run_args(None).task == ""


def test_config_defaults_and_overrides():
    default = LongHorizonConfig.from_mapping(None)
    assert default.enabled
    assert default.default_time_budget_minutes == 120.0
    template = files("jiuwenswarm").joinpath("resources", "config.yaml")
    packaged = yaml.safe_load(template.read_text(encoding="utf-8"))
    assert packaged["long_horizon"]["default_time_budget_minutes"] == default.default_time_budget_minutes
    custom = LongHorizonConfig.from_mapping({"long_horizon": {
        "enabled": False, "default_time_budget_minutes": None, "human_question_timeout_seconds": "bad",
    }})
    assert custom.enabled is False
    assert custom.default_time_budget_minutes is None
    assert custom.human_question_timeout_seconds == 600.0


@pytest.mark.parametrize("requested", [None, 999, -1, float("inf"), float("nan"), True, 10**400])
def test_request_cannot_extend_the_default_budget_or_supply_host_metadata(tmp_path, requested):
    handle = _handle(tmp_path, args={"task": "add a flag", "unattended": True, "_relaunch_kind": "resume",
                                   "run_id": "other", "host_observation": {"timeout_seconds": 1},
                                   "time_budget_minutes": requested})
    context = build_run_context(handle, now=1000.0)
    assert context.deadline_unix == 1000.0 + 120 * 60
    assert context.host_observation is None
    assert not context.is_resume and context.run_id == "run-1"


@pytest.mark.parametrize(("cap", "requested", "minutes"), [(5, 30, 5), (120, 1, 1), (None, 140, 140),
                                                              (None, None, None), ("bad", 200, 120)])
def test_host_and_request_use_the_tighter_budget(tmp_path, cap, requested, minutes):
    handle = _handle(tmp_path, config={"long_horizon": {"default_time_budget_minutes": cap}},
                     args={"task": "edit", "time_budget_minutes": requested})
    context = build_run_context(handle, now=1000.0)
    assert context.deadline_unix == (1000.0 + minutes * 60 if minutes is not None else None)


def test_missing_publication_cannot_grant_a_binding(tmp_path, monkeypatch):
    from jiuwenswarm.long_horizon.host import trust

    monkeypatch.setattr(trust, "published_workflow_digest", lambda: (tmp_path / "not-published").read_bytes())
    assert build_run_context(_handle(tmp_path)) is None


def test_published_workflow_is_trusted_and_a_modified_copy_is_not(tmp_path):
    assert is_published_workflow(str(_PUBLISHED_WORKFLOW))
    copy = tmp_path / "workflow.py"
    shutil.copy2(_PUBLISHED_WORKFLOW, copy)
    assert is_published_workflow(str(copy))
    copy.write_text(copy.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
    assert not is_published_workflow(str(copy))
    assert not is_published_workflow(str(tmp_path / "missing.py"))


def test_build_run_context_binds_only_trusted_enabled_runs(tmp_path):
    context = build_run_context(_handle(tmp_path), now=1000.0)
    assert context is not None
    assert context.args.task == "add a flag"
    assert context.deadline_unix == 1000.0 + 30 * 60
    assert context.artifacts_root == (tmp_path / "team").resolve() / "long-horizon" / "run-1"
    assert context.unavailable_reason is None and not context.is_resume

    untrusted = tmp_path / "other.py"
    untrusted.write_text("META = {}\n", encoding="utf-8")
    assert build_run_context(_handle(tmp_path, script=untrusted)) is None
    bypass = build_run_context(_handle(
        tmp_path, script=untrusted, config={"long_horizon": {"trust_unpublished_scripts": True}}))
    assert bypass is None
    assert build_run_context(_handle(tmp_path, script=tmp_path / "missing.py")) is None
    assert build_run_context(_handle(tmp_path, config={"long_horizon": {"enabled": False}})) is None


def test_build_run_context_marks_projectless_and_relaunched_runs(tmp_path):
    projectless = build_run_context(_handle(tmp_path, project=False))
    assert projectless is not None and projectless.unavailable_reason
    with pytest.raises(LongHorizonHostError):
        projectless.require_available()
    for kind in ("resume", "relaunch"):
        relaunched = build_run_context(_handle(tmp_path, extra={"_relaunch_kind": kind}))
        assert relaunched is not None and relaunched.is_resume


def test_controller_binds_in_the_registering_context_and_releases_the_lock(tmp_path):
    controller = LongHorizonAwareController()
    handle = _handle(tmp_path)
    assert current_run() is None
    controller.register(handle)
    try:
        bound = current_run()
        assert bound is not None and bound.run_id == "run-1"
        assert require_run() is bound
        assert bound.lock_held
        assert locks.holder(bound.project_dir) == "run-1"
    finally:
        controller.deregister("run-1")
    assert current_run() is None
    assert locks.holder(tmp_path / "proj") is None


def test_second_run_on_the_same_project_is_unavailable(tmp_path):
    first, second = LongHorizonAwareController(), LongHorizonAwareController()
    first.register(_handle(tmp_path, run_id="run-a"))
    try:
        second.register(_handle(tmp_path, run_id="run-b"))
        try:
            blocked = second.bound_context("run-b")
            assert blocked is not None and not blocked.lock_held
            assert "run-a" in (blocked.unavailable_reason or "")
        finally:
            second.deregister("run-b")
        assert locks.holder(tmp_path / "proj") == "run-a"
    finally:
        first.deregister("run-a")


@pytest.mark.parametrize("disabled", [False, True])
def test_team_manager_keeps_unrelated_and_disabled_runs_unchanged(tmp_path, disabled):
    from openjiuwen.agent_teams.workflow.backends.team_worker_backend import TeamWorkerBackend

    from jiuwenswarm.agents.harness.team.team_manager import _new_background_task_controller

    controller = _new_background_task_controller()
    assert isinstance(controller, LongHorizonAwareController)
    script = tmp_path / "plain.py"
    script.write_text("META = {}\n", encoding="utf-8")
    handle = _handle(tmp_path, script=_PUBLISHED_WORKFLOW if disabled else script, run_id="plain",
                     config={"long_horizon": {"enabled": not disabled}})
    handle.backend = TeamWorkerBackend(model=None)
    original = handle.backend.run
    controller.register(handle)
    try:
        assert controller.bound_context("plain") is None
        assert handle.backend.run == original and "run" not in vars(handle.backend)
        assert locks.holder(tmp_path / "proj") is None
        assert current_run() is None
    finally:
        controller.deregister("plain")
    assert handle.backend.run == original and "run" not in vars(handle.backend)


def test_require_run_explains_how_to_launch():
    with pytest.raises(LongHorizonHostError) as error:
        require_run()
    assert error.value.code == "host_unbound"
