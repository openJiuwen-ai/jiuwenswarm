# -*- coding: utf-8 -*-
"""ppt-rsi「停止任务」回归：terminate 必须真正停掉 ppt_opt 流程。

覆盖：RUNNING 任务 terminate 写入 ppt_flow/cancel.json 并取消执行协程（后续步骤不再
执行、ppt_flow/task.json 落 STOPPED）；PAUSED（Brief 待确认）任务 terminate 同样落
终止信号；终止信号被 agent-core 的 Budget.check() / run_rounds 识别；正常结束后不残留
执行登记。
"""
import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

import openjiuwen.rsi.artifact_rsi.ppt_opt.flow as flow_mod
from jiuwenswarm.agents.harness.common.rsi import ArtifactEngineAdapter, build_rsi_service_context
from jiuwenswarm.agents.harness.common.rsi.presentation_provider import (
    PresentationArtifactProvider,
    _write_json,
)

_STOP_REASON = "用户终止"


class _FakeFlow:
    """Stand-in for ``ppt_opt.flow.run_rounds``: long steps that record their fate."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.started = asyncio.Event()

    async def __call__(self, requirement, *, workspace, rounds, model, model_name, config, materials=None, templates=None):
        workspace = Path(workspace)
        _write_json(workspace / "task.json", {"task_id": "ppt", "status": "GENERATE"})
        self.events.append("start")
        self.started.set()
        try:
            for step in range(1, 21):
                await asyncio.sleep(0.05)
                self.events.append(f"step{step}")
            self.events.append("finished")
        except asyncio.CancelledError:
            self.events.append("cancelled")
            raise
        finally:
            # The real flow persists its in-memory (non-terminal) state while unwinding.
            _write_json(workspace / "task.json", {"task_id": "ppt", "status": "GENERATE", "inflight": {"stage": "GENERATE"}})
        return SimpleNamespace(
            status="COMPLETED", stop_reason="done", question="", artifact=None,
            wait_reason=None, brief_revision=0, task={}, brief=None,
        )


@pytest_asyncio.fixture
async def ctx(tmp_path, monkeypatch):
    context = build_rsi_service_context(tmp_path)
    provider = PresentationArtifactProvider(context.tasks_root)
    context.register_adapters({
        "ARTIFACT:PRESENTATION": ArtifactEngineAdapter(
            "PRESENTATION",
            provider,
            model_resolver=lambda model_id: object(),
            requires_model=True,
            tasks_root=context.tasks_root,
        ),
    })
    context.provider = provider
    flow = _FakeFlow()
    monkeypatch.setattr(flow_mod, "run_rounds", flow)
    context.flow = flow
    yield context
    await context.worker.aclose()


def _create_ppt_task(ctx) -> str:
    return ctx.task_service.create({
        "scenario": "ARTIFACT", "artifact_type": "PRESENTATION", "name": "ppt",
        "model_refs": {"optimizer": "opt-model"}, "optimization_instruction": "做一页汇报",
        "max_iterations": 3,
    })["task_id"]


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


async def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return bool(predicate())


@pytest.mark.asyncio
async def test_terminate_stops_running_flow_and_cancels_runner(ctx):
    """RUNNING：停止后流程在当前步骤即被取消，而不是跑完剩余轮次。"""
    task_id = _create_ppt_task(ctx)
    ctx.worker.enqueue(task_id)
    assert await asyncio.wait_for(ctx.flow.started.wait(), 5)
    assert await _wait_until(lambda: "step2" in ctx.flow.events)

    ctx.worker.cancel(task_id, "terminate")

    assert await _wait_until(lambda: ctx.store.get(task_id).status == "TERMINATED")
    assert await _wait_until(lambda: "cancelled" in ctx.flow.events)
    assert await _wait_until(lambda: not ctx.worker._winding_down)
    assert await _wait_until(lambda: ctx.provider._inflight == {})
    # Several step intervals later nothing else may have run.
    await asyncio.sleep(0.2)
    assert ctx.flow.events[-1] == "cancelled"
    assert "finished" not in ctx.flow.events

    run_dir = ctx.tasks_root / task_id / "run"
    assert (run_dir / "ppt_flow" / "cancel.json").is_file()
    assert _read_json(run_dir / "presentation_state.json")["status"] == "terminated"
    assert _read_json(run_dir / "presentation_report.json")["status"] == "terminated"
    # Mirrored only after run_rounds persisted its own (non-terminal) state.
    flow_task = _read_json(run_dir / "ppt_flow" / "task.json")
    assert (flow_task["status"], flow_task["stop_reason"]) == ("STOPPED", _STOP_REASON)


@pytest.mark.asyncio
async def test_terminate_paused_task_still_drops_stop_signal(ctx):
    """PAUSED（等 Brief 确认，没有在执行的协程）：终止同样落信号并同步 ppt_flow。"""
    task_id = _create_ppt_task(ctx)
    for current, target in [("CREATED", "QUEUED"), ("QUEUED", "RUNNING"), ("RUNNING", "PAUSED")]:
        ctx.store.update_status(task_id, [current], target, cause="test")
    run_dir = ctx.tasks_root / task_id / "run"
    _write_json(run_dir / "ppt_flow" / "task.json", {
        "task_id": "ppt", "status": "WAIT_USER", "wait_reason": "brief_questions", "brief_revision": 1,
    })
    _write_json(run_dir / "presentation_state.json", {"task_id": task_id, "status": "paused"})

    result = await ctx.provider.terminate(task_id)

    assert result.status == "terminated"
    assert (run_dir / "ppt_flow" / "cancel.json").is_file()
    assert _read_json(run_dir / "presentation_state.json")["status"] == "terminated"
    assert _read_json(run_dir / "ppt_flow" / "task.json")["status"] == "STOPPED"


@pytest.mark.asyncio
async def test_terminate_keeps_completed_snapshot_but_still_signals(tmp_path):
    """已完成的快照不被改写；终止信号仍然落盘（幂等、可重复调用）。"""
    provider = PresentationArtifactProvider(tmp_path)
    run_dir = tmp_path / "task" / "run"
    _write_json(run_dir / "presentation_state.json", {"task_id": "task", "status": "completed", "best_node_id": "n1"})

    first = await provider.terminate("task")
    second = await provider.terminate("task")

    assert (first.status, second.status) == ("completed", "completed")
    assert _read_json(run_dir / "presentation_state.json")["status"] == "completed"
    assert (run_dir / "ppt_flow" / "cancel.json").is_file()


@pytest.mark.asyncio
async def test_terminated_workspace_is_rejected_by_ppt_opt(tmp_path):
    """契约：terminate 写入的位置正是 agent-core 读取的位置，之后的流程无法再启动。"""
    from openjiuwen.rsi.artifact_rsi.ppt_opt.budget import Budget, BudgetExceeded
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow import run_rounds
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import FlowConfig

    provider = PresentationArtifactProvider(tmp_path)
    await provider.terminate("task")
    flow_ws = tmp_path / "task" / "run" / "ppt_flow"

    budget = Budget(flow_ws / "budget")
    budget.initialize(None, 60)
    budget.start()
    with pytest.raises(BudgetExceeded, match=_STOP_REASON):
        budget.check()

    flow = await run_rounds("做一页汇报", workspace=flow_ws, rounds=2, model=None, config=FlowConfig())
    assert (flow.status, flow.stop_reason) == ("STOPPED", _STOP_REASON)


@pytest.mark.asyncio
async def test_run_registry_is_cleared_after_normal_completion(ctx):
    """正常跑完（未被终止）时不能残留执行登记，否则下次 terminate 会误取消。"""
    task_id = _create_ppt_task(ctx)
    ctx.worker.enqueue(task_id)
    # The fake flow produces no deck, so the run ends FAILED rather than COMPLETED;
    # what matters here is that it returned on its own instead of being cancelled.
    assert await _wait_until(lambda: ctx.store.get(task_id).status in {"COMPLETED", "FAILED"})

    assert ctx.flow.events[-1] == "finished"
    assert ctx.provider._inflight == {}
