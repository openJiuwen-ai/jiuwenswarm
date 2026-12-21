# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Use the real SwarmFlow retry loop and TeamWorkerBackend with a local worker."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextvars import Context
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from openjiuwen.agent_teams.runtime.background_task_controller import SwarmflowRunHandle
from openjiuwen.agent_teams.workflow.backends.team_worker_backend import TeamWorkerBackend
from openjiuwen.agent_teams.workflow.engine.errors import BackendError, BudgetExhausted, WorkflowAborted
from openjiuwen.agent_teams.workflow.engine.progress import ProgressKind
from openjiuwen.agent_teams.workflow.engine.runner import run_workflow

from jiuwenswarm.long_horizon.host import locks
from jiuwenswarm.long_horizon.host.controller import LongHorizonAwareController
from jiuwenswarm.long_horizon.host.scope import active_scope
from jiuwenswarm.long_horizon.host.scope_rail import build_stage_scope_rail
from jiuwenswarm.long_horizon.host.trust import _PUBLISHED_WORKFLOW

_SCRIPT = """
from jiuwenswarm.long_horizon.flow import lh
from jiuwenswarm.long_horizon.flow.implement import run_coding_stage
from jiuwenswarm.long_horizon.host.scope import scoped_agent, POLICY_FULL, POLICY_READ_ONLY

META = {"name": "coding-retries"}

async def run(args):
    state = await lh.start(args)
    stage = args["stage"]
    if stage == "p1":
        await lh.freeze(state)
        await run_coding_stage(state, stage=stage, prompt="edit", phase="P1", label="P1", timeout=10)
        return state.last_coding_failure
    coding = stage == "r1"
    output, record = await scoped_agent(
        state.ctx, stage=stage, prompt="test", root=state.project_dir, coding=coding,
        policy=POLICY_FULL if coding else POLICY_READ_ONLY, timeout=args["timeout"],
    )
    return output
"""


def _handle(tmp_path: Path, backend: Any, stage: str = "r1", timeout: float = 10) -> SwarmflowRunHandle:
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("original", encoding="utf-8")
    args = {"task": "edit", "stage": stage, "timeout": timeout}
    build = SimpleNamespace(config={},
                            project_dir=str(project), team_ws_root=str(tmp_path / "team"))
    return SwarmflowRunHandle(
        task_id="task", run_id="run", abort_event=None, backend=backend, session_id="session",
        inputs={"script_path": str(_PUBLISHED_WORKFLOW), "args": args}, native=SimpleNamespace(build_context=build),
    )


async def _run(
    tmp_path: Path,
    stage: str,
    execute: Callable[..., Awaitable[str]],
    *,
    timeout: float = 10,
) -> tuple[Any, list]:
    backend = TeamWorkerBackend(model=None)
    backend._execute_worker = execute
    handle = _handle(tmp_path, backend, stage, timeout)
    controller = LongHorizonAwareController()
    # Only the retry-loop fixture uses a synthetic script. Scope its publication to this registration.
    fixture_path = tmp_path / "workflow.py"
    fixture_path.write_text(_SCRIPT, encoding="utf-8")
    handle.inputs["script_path"] = str(fixture_path)
    events = []
    with patch("jiuwenswarm.long_horizon.host.controller.is_published_workflow",
               side_effect=lambda path: Path(path).read_text(encoding="utf-8") == _SCRIPT):
        controller.register(handle)
    try:
        assert TeamWorkerBackend(model=None).run.__func__ is TeamWorkerBackend.run
        result = await run_workflow(
            handle.inputs["script_path"], args=handle.inputs["args"], backend=backend,
            run_id=handle.run_id, progress_sink=events.append,
        )
        return result, events
    finally:
        controller.deregister(handle.run_id)
        assert "run" not in vars(backend)


def test_unsupported_backend_blocks_without_leaking_the_project_lock(tmp_path: Path) -> None:
    class ReadOnlyBackend:
        __slots__ = ()

        async def run(self) -> None:
            raise AssertionError("a blocked run must not start workers")

    controller = LongHorizonAwareController()
    handle = _handle(tmp_path, ReadOnlyBackend())
    controller.register(handle)
    try:
        assert "unsafe retries" in controller.bound_context(handle.run_id).unavailable_reason
        assert locks.holder(tmp_path / "project") is None
    finally:
        controller.deregister(handle.run_id)
    assert not controller._active


def test_reused_handle_keeps_the_new_epoch_guard_until_its_own_cleanup(tmp_path: Path) -> None:
    controller = LongHorizonAwareController()
    handle = _handle(tmp_path, TeamWorkerBackend(model=None))
    first, second = Context(), Context()
    first.run(controller.register, handle)
    guarded = handle.backend.run
    second.run(controller.register, handle)
    first.run(controller.deregister, handle.run_id)
    try:
        assert controller._active[handle.run_id] is handle
        assert handle.backend.run is guarded
    finally:
        second.run(controller.deregister, handle.run_id)
    assert "run" not in vars(handle.backend)
    assert not controller._active


def test_failed_guard_cleanup_still_releases_the_lock_and_handle(tmp_path: Path) -> None:
    class BoundBackend(TeamWorkerBackend):
        def __delattr__(self, name: str) -> None:
            if name == "run":
                raise AttributeError("read-only binding")
            super().__delattr__(name)

    controller = LongHorizonAwareController()
    handle = _handle(tmp_path, BoundBackend(model=None))
    controller.register(handle)
    try:
        assert controller.bound_context(handle.run_id).lock_held
    finally:
        controller.deregister(handle.run_id)
    assert locks.holder(tmp_path / "project") is None
    assert not controller._active


@pytest.mark.asyncio
async def test_published_workflow_seals_failed_repair_before_returning_to_p0(tmp_path, monkeypatch):
    """Exercise the retry guard, snapshot chain and default fallback in one engine run."""
    from jiuwenswarm.long_horizon.flow import lh
    from jiuwenswarm.long_horizon.flow.public_checks import PublicChecks
    from jiuwenswarm.long_horizon.host.checks import CheckSpec

    async def prepared(*args):
        return None

    async def reviewed(*args):
        return PublicChecks(True, [CheckSpec("suite-ac1-check1", "test -s app.py", source="suite")])

    calls = []

    async def execute(*args, **kwargs):
        scope = active_scope()
        rail = build_stage_scope_rail(None)
        await rail.before_invoke(None)
        calls.append(scope.stage)
        path = scope.root / "app.py"
        if scope.stage == "p0":
            path.write_text("draft")
            await rail.after_invoke(SimpleNamespace(inputs=SimpleNamespace(result={})))
            return "Draft ready."
        assert scope.stage == "p1" and path.read_text() == "draft"
        path.write_text("unfinished")
        await rail.after_invoke(SimpleNamespace(inputs=SimpleNamespace(result={"error": "completion_timeout"})))
        raise BackendError("worker failed after editing")

    monkeypatch.setattr(lh, "understand", prepared)
    monkeypatch.setattr(lh, "plan", prepared)
    monkeypatch.setattr(lh, "_public_checks", reviewed)
    backend = TeamWorkerBackend(model=None)
    backend._execute_worker = execute
    handle = _handle(tmp_path, backend)
    controller = LongHorizonAwareController()
    controller.register(handle)
    try:
        report = await run_workflow(
            handle.inputs["script_path"], args=handle.inputs["args"], backend=backend, run_id=handle.run_id,
        )
    finally:
        controller.deregister(handle.run_id)
    assert calls == ["p0", "p1"]
    assert report["status"] == "partial" and report["stop_reason"] == "repair_failed_retained_p0", report
    assert report["worker_summary"] == "Draft ready."
    assert (tmp_path / "project/app.py").read_text() == "draft"
    state = json.loads((Path(report["artifacts_dir"]) / "records/state.json").read_text())
    draft, repair = state["workspace"]["candidates"]
    assert repair["parent_commit"] == draft["commit"] and repair["tree"] != draft["tree"]
    assert state["workspace"]["latest"] == "p0" and not state["verifications"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error,preflight", [
    (BackendError("failed", tokens=17, model="local"), False),
    (TimeoutError(), False),
    (RuntimeError(), False),
    (RuntimeError(), True),
])
async def test_started_coding_failure_reaches_lh_before_retry(
    tmp_path: Path, error: Exception, preflight: bool,
) -> None:
    calls = []

    async def execute(*args: Any, **kwargs: Any) -> str:
        rail = build_stage_scope_rail(None)
        if preflight and rail.scope.record.builds == 1:
            raise BackendError("build failed before invoking the worker")
        await rail.before_invoke(None)
        path = active_scope().root / "app.py"
        calls.append(path.read_text(encoding="utf-8"))
        path.write_text("partial", encoding="utf-8")
        await rail.after_invoke(SimpleNamespace(inputs=SimpleNamespace(result={"error": "failed"})))
        raise error

    failure, events = await _run(tmp_path, "p1", execute)
    assert calls == ["original"]
    assert failure["status"] == "failed" and failure["changed"] and failure["commit"]
    assert failure["worker_started"] and failure["worker_stopped"]
    assert (tmp_path / "project/app.py").read_text(encoding="utf-8") == "partial"
    path = tmp_path / "team/long-horizon/run/records/coding-calls" / f"{failure['call_id']}.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["builds"] == (2 if preflight else 1)
    assert saved["attempts"][-1]["retry_suppressed"]
    failed = [event for event in events if event.kind == ProgressKind.AGENT_FAILED]
    assert len(failed) == 1
    if isinstance(error, BackendError):
        assert (failed[0].tokens, failed[0].model) == (17, "local")


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["r1", "review"])
async def test_pre_invoke_errors_and_read_only_workers_keep_native_retries(tmp_path: Path, stage: str) -> None:
    calls = []

    async def execute(*args: Any, **kwargs: Any) -> str:
        calls.append(stage)
        rail = build_stage_scope_rail(None)
        if stage == "r1" and len(calls) < 3:
            raise TimeoutError("worker not started")
        await rail.before_invoke(None)
        await rail.after_invoke(SimpleNamespace(inputs=SimpleNamespace(result={})))
        if len(calls) < 3:
            raise BackendError("read-only call failed")
        return "ok"

    result, _ = await _run(tmp_path, stage, execute)
    assert result == "ok" and len(calls) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", [WorkflowAborted(), BudgetExhausted("empty"), asyncio.CancelledError()])
async def test_started_worker_propagates_control_signals(tmp_path: Path, signal: BaseException) -> None:
    async def execute(*args: Any, **kwargs: Any) -> str:
        await build_stage_scope_rail(None).before_invoke(None)
        raise signal

    with pytest.raises(type(signal)):
        await _run(tmp_path, "r1", execute)


@pytest.mark.asyncio
async def test_outer_stage_timeout_still_cancels_the_worker(tmp_path: Path) -> None:
    cancelled = asyncio.Event()

    async def execute(*args: Any, **kwargs: Any) -> str:
        await build_stage_scope_rail(None).before_invoke(None)
        try:
            await asyncio.sleep(5)
            return "unexpected"
        finally:
            cancelled.set()

    with pytest.raises(TimeoutError):
        await _run(tmp_path, "r1", execute, timeout=.2)
    assert cancelled.is_set()
