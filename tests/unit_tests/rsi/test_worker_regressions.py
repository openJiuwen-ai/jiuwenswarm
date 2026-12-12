# -*- coding: utf-8 -*-
"""RSI PR !5798 检视修复回归测试（worker 队列可靠性 / 推送调度 / 投影契约 / store 锁）。

覆盖：F1 enqueue 运行中入队、F4 QUEUED 幂等、F2 _run_loop 容错、
F3 merge_results 锁内落盘、F5 async send_push 调度、F7 derive_progress 404、
F9 树拓扑 parent 解析、F10 畸形载荷防御、F11 任务索引优先删除与物理清理容错、
F12 公开回调 setter。
"""
import asyncio
import contextlib
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rsi import build_rsi_service_context
from jiuwenswarm.agents.harness.common.rsi.errors import (
    RsiNotReady,
    RsiScenarioNotSupported,
    RsiTaskNotFound,
    RsiTaskStateConflict,
)
from jiuwenswarm.agents.harness.common.rsi.events import EngineEvent
from jiuwenswarm.agents.harness.common.rsi.models import RsiTask, TaskStatus, utcnow_iso
from jiuwenswarm.server.rsi import RsiAgentServerHandlers


@pytest.fixture
def ctx():
    with tempfile.TemporaryDirectory() as tmp:
        yield build_rsi_service_context(Path(tmp))


def _create(ctx, name="t"):
    return ctx.task_service.create({
        "scenario": "HARNESS",
        "name": name,
        "input_file": "C:/d.json",
        "model_refs": {"optimizer": "o", "tester": "e"},
    })["task_id"]


class _ControlAdapter:
    supports_pause = True
    supports_resume = True

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.pause_started = asyncio.Event()
        self.pause_release = asyncio.Event()
        self.terminate_started = asyncio.Event()
        self.terminate_release = asyncio.Event()

    async def pause(self, task_id: str):
        self.calls.append(f"pause:{task_id}")
        self.pause_started.set()
        await self.pause_release.wait()
        return SimpleNamespace(status="PAUSED")

    async def terminate(self, task_id: str):
        self.calls.append(f"terminate:{task_id}")
        self.terminate_started.set()
        await self.terminate_release.wait()
        return SimpleNamespace(status="TERMINATED")


def _mark_running(ctx, task_id: str) -> None:
    ctx.store.update_status(task_id, ["CREATED"], "QUEUED", cause="test")
    ctx.store.update_status(task_id, ["QUEUED"], "RUNNING", cause="test")


class TestWorkerEnqueue:
    async def test_enqueue_while_running_still_queues(self, ctx, monkeypatch):
        """F1：运行中分支必须入队（PR !5798 #1/#60），只改状态会导致任务永久卡 QUEUED。"""
        monkeypatch.setattr(ctx.worker, "_ensure_runner", lambda: None)
        t1 = _create(ctx, "t1")
        t2 = _create(ctx, "t2")
        ctx.store.update_status(t1, ["CREATED"], "QUEUED", cause="test")
        ctx.store.update_status(t1, ["QUEUED"], "RUNNING", cause="test")
        gate = asyncio.Event()
        blocker = asyncio.create_task(gate.wait())
        ctx.worker._running_task_id = t1
        ctx.worker._run_task = blocker
        try:
            status = ctx.worker.enqueue(t2)
            assert status == TaskStatus.QUEUED.value
            assert ctx.worker._queue.qsize() == 1
            assert ctx.store.get(t2).status == "QUEUED"
        finally:
            blocker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await blocker

    def test_enqueue_queued_task_idempotent(self, ctx, monkeypatch):
        """F4：QUEUED 任务重复 enqueue 不抛错、不重复入队（避免 QUEUED→QUEUED 自冲突）。"""
        monkeypatch.setattr(ctx.worker, "_ensure_runner", lambda: None)
        t = _create(ctx)
        assert ctx.worker.enqueue(t) == TaskStatus.QUEUED.value
        assert ctx.worker.enqueue(t) == TaskStatus.QUEUED.value
        assert ctx.worker._queue.qsize() == 1
        assert ctx.store.get(t).status == "QUEUED"

    def test_enqueue_paused_rejected(self, ctx, monkeypatch):
        monkeypatch.setattr(ctx.worker, "_ensure_runner", lambda: None)
        t = _create(ctx)
        ctx.store.update_status(t, ["CREATED"], "QUEUED", cause="t")
        ctx.store.update_status(t, ["QUEUED"], "PAUSED", cause="t")
        with pytest.raises(RsiTaskStateConflict):
            ctx.worker.enqueue(t)


class TestWorkerRunLoop:
    async def test_queued_presentation_resolves_its_model_without_global_registration(self, ctx, monkeypatch):
        from jiuwenswarm.agents.harness.common.rsi.model_resolver import RsiModelConfigResolver

        resolver = RsiModelConfigResolver(
            config_loader=lambda: {}, defaults_loader=lambda _: [], zen_loader=lambda: [],
        )
        seen = []

        async def execute(task_id, **kwargs):
            model = ctx.store.get(task_id).model_refs["optimizer"]
            entry, _ = resolver.resolve(model)
            seen.append(entry["model_client_config"]["api_key"])

        monkeypatch.setattr(ctx.worker, "_run_until_slot_free", execute)
        name = "deepseek-v4.1-flash-1017"
        for key in ("fixture-one", "fixture-two"):
            task_id = ctx.task_service.create({
                "name": name, "scenario": "ARTIFACT", "artifact_type": "PRESENTATION",
                "optimization_instruction": "Make three slides", "model_refs": {"optimizer": name},
            })["task_id"]
            ctx.task_service.start({"task_id": task_id, "_relay_model_config": {
                "model_name": name, "api_key": key, "api_base": "http://example.invalid/v1",
                "client_provider": "OpenAI", "custom_headers": {},
            }}, worker=ctx.worker)

        try:
            await asyncio.wait_for(ctx.worker._queue.join(), timeout=3)
            assert seen == ["fixture-one", "fixture-two"]
            assert not resolver.entries()
        finally:
            ctx.worker._run_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ctx.worker._run_task

    async def test_run_loop_survives_state_conflict(self, ctx, monkeypatch):
        """F2：单个任务状态冲突不拖垮 worker；finally 清理 _running_task_id + task_done。"""
        t = _create(ctx)
        original = ctx.store.update_status

        def _conflicting(task_id, from_states, to_state, cause=""):
            if cause == "worker.start":
                raise RsiTaskStateConflict(f"conflict {task_id}")
            return original(task_id, from_states, to_state, cause)

        monkeypatch.setattr(ctx.store, "update_status", _conflicting)
        ctx.store.update_status(t, ["CREATED"], "QUEUED", cause="enqueue")
        ctx.worker._queue.put_nowait(t)
        ctx.worker._last_enqueued = t
        runner = asyncio.create_task(ctx.worker._run_loop())
        await asyncio.sleep(0.05)
        assert not runner.done()
        assert ctx.worker._running_task_id is None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    async def test_terminate_cancels_harness_runner_and_continues_queue(self, ctx):
        """Harness 取消必须停止内层执行，并在清理后继续消费队列。"""

        class NonTerminatingAdapter:
            supports_terminate = False

            def __init__(self) -> None:
                self.started: list[str] = []
                self.activity: list[tuple[str, str]] = []
                self.active: set[str] = set()
                self.first_started = asyncio.Event()
                self.first_cancelled = asyncio.Event()
                self.first_cleaned = asyncio.Event()
                self.second_completed = asyncio.Event()
                self.first_task_id = ""
                self.overlap_detected = False

            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del on_event
                task_id = request.task_id
                self.started.append(task_id)
                self.activity.append(("started", task_id))
                if self.active:
                    self.overlap_detected = True
                self.active.add(task_id)
                try:
                    if task_id == self.first_task_id:
                        self.first_started.set()
                        await asyncio.Event().wait()
                    self.activity.append(("completed", task_id))
                    return SimpleNamespace(status="completed")
                except asyncio.CancelledError:
                    self.activity.append(("cancelled", task_id))
                    if task_id == self.first_task_id:
                        self.first_cancelled.set()
                    raise
                finally:
                    self.active.remove(task_id)
                    self.activity.append(("cleaned", task_id))
                    if task_id == self.first_task_id:
                        self.first_cleaned.set()
                    else:
                        self.second_completed.set()

        adapter = NonTerminatingAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        first = _create(ctx, "harness-first")
        second = _create(ctx, "harness-second")
        adapter.first_task_id = first

        ctx.worker.enqueue(first)
        ctx.worker.enqueue(second)
        await asyncio.wait_for(adapter.first_started.wait(), timeout=1)

        assert ctx.worker.cancel(first, "terminate") == TaskStatus.TERMINATED.value
        await asyncio.wait_for(adapter.first_cancelled.wait(), timeout=1)
        await asyncio.wait_for(adapter.first_cleaned.wait(), timeout=1)
        await asyncio.wait_for(adapter.second_completed.wait(), timeout=1)
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001

        assert adapter.started == [first, second]
        assert not adapter.overlap_detected
        assert [kind for kind, task_id in adapter.activity if task_id == first] == [
            "started",
            "cancelled",
            "cleaned",
        ]
        assert ctx.store.get(first).status == TaskStatus.TERMINATED.value
        assert ctx.store.get(second).status == TaskStatus.COMPLETED.value
        worker_loop = ctx.worker._run_task  # noqa: SLF001
        assert worker_loop is not None
        assert not worker_loop.done()
        worker_loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker_loop

    async def test_terminate_before_runner_registration_does_not_start_stale_run(
        self, ctx, monkeypatch
    ):
        """竞态下的终止意图必须取消随后注册的 runner。"""

        class NonTerminatingAdapter:
            supports_terminate = False

            def __init__(self) -> None:
                self.run_calls: list[str] = []
                self.second_started = asyncio.Event()
                self.second_task_id = ""

            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del on_event
                self.run_calls.append(request.task_id)
                if request.task_id == self.second_task_id:
                    self.second_started.set()
                return SimpleNamespace(status="completed")

        adapter = NonTerminatingAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        first = _create(ctx, "race-first")
        second = _create(ctx, "race-second")
        adapter.second_task_id = second
        supervisor_started = asyncio.Event()
        release_supervisor = asyncio.Event()
        original = ctx.worker._run_until_slot_free  # noqa: SLF001

        async def delayed_supervisor(task_id, *, resume=False, generation):
            supervisor_started.set()
            await release_supervisor.wait()
            return await original(task_id, resume=resume, generation=generation)

        monkeypatch.setattr(ctx.worker, "_run_until_slot_free", delayed_supervisor)
        ctx.worker.enqueue(first)
        ctx.worker.enqueue(second)
        await asyncio.wait_for(supervisor_started.wait(), timeout=1)

        assert ctx.worker.cancel(first, "terminate") == TaskStatus.TERMINATED.value
        release_supervisor.set()
        await asyncio.wait_for(adapter.second_started.wait(), timeout=1)
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001

        assert adapter.run_calls == [second]
        assert ctx.store.get(first).status == TaskStatus.TERMINATED.value
        assert ctx.store.get(second).status == TaskStatus.COMPLETED.value
        worker_loop = ctx.worker._run_task  # noqa: SLF001
        assert worker_loop is not None
        assert not worker_loop.done()
        worker_loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker_loop

    async def test_stale_runner_cannot_apply_result_to_new_generation(self, ctx):
        """旧 execution 的结果不能改写新 generation 的公开状态。"""

        class ImmediateAdapter:
            supports_terminate = False

            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del request, on_event
                return SimpleNamespace(status="completed")

        adapter = ImmediateAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx, "stale-generation")
        _mark_running(ctx, task_id)
        ctx.worker._execution_generations[task_id] = 2  # noqa: SLF001

        await ctx.worker._execute_task(task_id, generation=1)  # noqa: SLF001

        assert ctx.store.get(task_id).status == TaskStatus.RUNNING.value

    async def test_persist_results_delegates_to_store_merge(self, ctx, monkeypatch):
        """F3：_persist_results 委托 store.merge_results（锁内读-改-写），不再直接写 task.json。"""
        t = _create(ctx)
        captured: dict = {}

        def fake_merge(task_id, results):
            captured["task_id"] = task_id
            captured["results"] = dict(results)

        monkeypatch.setattr(ctx.store, "merge_results", fake_merge)

        class FakeResult:
            best_score = 0.8
            state_path = "/s"
            report_path = None  # None 应跳过

        ctx.worker._persist_results(t, FakeResult())
        assert captured["task_id"] == t
        assert captured["results"] == {"best_score": 0.8, "state_path": "/s"}

    async def test_provider_polling_timeout_returns_failure(self, ctx):
        """A Provider stuck in RUNNING must release the worker with a failure result."""

        class StuckAdapter:
            def __init__(self) -> None:
                self.terminate_calls: list[str] = []

            def read_state(self, task_id: str):
                del task_id
                return SimpleNamespace(status="running")

            async def terminate(self, task_id: str):
                self.terminate_calls.append(task_id)
                return SimpleNamespace(status="TERMINATED")

        adapter = StuckAdapter()
        ctx.worker.provider_poll_timeout = 0.02
        result = await ctx.worker._wait_for_provider_terminal(  # noqa: SLF001
            "rsi-stuck",
            adapter,
            SimpleNamespace(status="running"),
        )

        assert result.status == "failed"
        assert result.error_code == "PROVIDER_TIMEOUT"
        assert result.error_message == "Provider 超时未进入终态"
        assert adapter.terminate_calls == ["rsi-stuck"]

    def test_provider_polling_has_no_default_wall_clock_cap(self, ctx):
        """Providers must not be killed by an implicit 30-minute watchdog."""
        paper = SimpleNamespace(artifact_type="PAPER", max_iterations=3)
        program = SimpleNamespace(artifact_type="PROGRAM", max_iterations=3)

        assert ctx.worker.provider_poll_timeout is None
        assert ctx.worker._provider_poll_timeout_for(paper) is None  # noqa: SLF001
        assert ctx.worker._provider_poll_timeout_for(program) is None  # noqa: SLF001

    async def test_paper_provider_waits_for_terminal_state_without_total_timeout(self, ctx):
        """A long-running paper Provider is allowed to finish normally."""

        class EventuallyCompleteAdapter:
            def __init__(self) -> None:
                self.reads = 0

            def read_state(self, task_id: str):
                del task_id
                self.reads += 1
                status = "completed" if self.reads >= 2 else "running"
                return SimpleNamespace(status=status, best_node_id="node-1")

        adapter = EventuallyCompleteAdapter()
        result = await ctx.worker._wait_for_provider_terminal(  # noqa: SLF001
            "rsi-paper-long-run",
            adapter,
            SimpleNamespace(status="running"),
            timeout=None,
        )

        assert result.status == "completed"
        assert adapter.reads == 2

    async def test_provider_timeout_does_not_block_next_queued_task(self, ctx):
        """Timeout terminalization lets the following queued task start."""

        class StuckAdapter:
            def __init__(self) -> None:
                self.run_tasks: list[str] = []

            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del on_event
                self.run_tasks.append(request.task_id)
                return SimpleNamespace(status="running")

            def read_state(self, task_id: str):
                del task_id
                return SimpleNamespace(status="running")

        adapter = StuckAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        ctx.worker.provider_poll_timeout = 0.02
        first = _create(ctx, "stuck-1")
        second = _create(ctx, "stuck-2")

        ctx.worker.enqueue(first)
        ctx.worker.enqueue(second)
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001

        assert adapter.run_tasks == [first, second]
        assert ctx.store.get(first).status == TaskStatus.FAILED.value
        assert ctx.store.get(second).status == TaskStatus.FAILED.value
        runner = ctx.worker._run_task
        assert runner is not None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    async def test_validation_failure_persists_provider_reason(self, ctx):
        class InvalidAdapter:
            def validate_input(self, *args, **kwargs):
                del args, kwargs
                return SimpleNamespace(
                    valid=False,
                    errors=[
                        {
                            "code": "ARTIFACT_NOT_FOUND",
                            "message": "nothing at /tmp/deleted-program",
                        }
                    ],
                )

        ctx.register_adapters({"HARNESS": InvalidAdapter()})
        task_id = _create(ctx, "deleted-input")
        ctx.worker.enqueue(task_id)
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001

        task = ctx.store.get(task_id)
        assert task.status == TaskStatus.FAILED.value
        assert task.status_history[-1]["cause"] == "nothing at /tmp/deleted-program"
        runner = ctx.worker._run_task  # noqa: SLF001
        assert runner is not None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    async def test_provider_failure_result_persists_error_message(self, ctx):
        class FailedAdapter:
            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del request, on_event
                return SimpleNamespace(
                    status="failed",
                    error_code="ENGINE_FAILED",
                    error_message="scorecard.json is invalid: missing script",
                )

        ctx.register_adapters({"HARNESS": FailedAdapter()})
        task_id = _create(ctx, "provider-failure")
        ctx.worker.enqueue(task_id)
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001

        task = ctx.store.get(task_id)
        assert task.status == TaskStatus.FAILED.value
        assert task.status_history[-1]["cause"] == "scorecard.json is invalid: missing script"
        runner = ctx.worker._run_task  # noqa: SLF001
        assert runner is not None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    async def test_provider_failure_uses_durable_snapshot_when_result_is_empty(self, ctx):
        class SnapshotFailureAdapter:
            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del request, on_event
                return SimpleNamespace(
                    status="failed",
                    error_code="PAPER_PIPELINE_FAILED",
                    error_message=None,
                )

            def read_state(self, task_id: str):
                del task_id
                return SimpleNamespace(
                    status="failed",
                    error_code="PAPER_PIPELINE_FAILED",
                    error_message="未生成可用的论文结果。",
                )

        ctx.register_adapters({"HARNESS": SnapshotFailureAdapter()})
        task_id = _create(ctx, "paper-snapshot-failure")
        ctx.worker.enqueue(task_id)
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001

        task = ctx.store.get(task_id)
        assert task.status == TaskStatus.FAILED.value
        assert task.status_history[-1]["cause"] == "未生成可用的论文结果。"
        runner = ctx.worker._run_task  # noqa: SLF001
        assert runner is not None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner


class TestProviderControl:
    async def test_pause_commits_state_after_provider_returns(self, ctx):
        adapter = _ControlAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx)
        _mark_running(ctx, task_id)

        assert ctx.worker.cancel(task_id, "pause") == TaskStatus.RUNNING.value
        assert ctx.store.get(task_id).status == TaskStatus.RUNNING.value
        control = ctx.worker._control_tasks[task_id]  # noqa: SLF001 - inspect scheduled control

        adapter.pause_release.set()
        await control

        assert ctx.store.get(task_id).status == TaskStatus.PAUSED.value

    async def test_pause_frees_the_queue_before_the_provider_confirms(self, ctx):
        """暂停一提出，排在后面的任务就该开始，而不是等收尾做完。

        pause 不会让引擎就地停下：Provider 先把在飞的那次扩展做完（一次模型调用
        加一次评测）。实测一次真实运行里这段花了 2 分 34 秒，期间执行位一直被占，
        第二个任务在队列里干等——等的是一件谁都不再要其结果的工作。
        """

        class BlockingAdapter:
            supports_pause = True
            supports_resume = True

            def __init__(self) -> None:
                self.started: list[str] = []
                self.release = asyncio.Event()

            def build_request(self, task_view, *, resume: bool = False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                del on_event
                self.started.append(request.task_id)
                await self.release.wait()
                return SimpleNamespace(status="completed")

            def read_state(self, task_id: str):
                del task_id
                return SimpleNamespace(status="completed")

            async def pause(self, task_id: str):
                del task_id
                return SimpleNamespace(status="PAUSED")

        adapter = BlockingAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        first = _create(ctx, "pausing")
        second = _create(ctx, "waiting")

        ctx.worker.enqueue(first)
        ctx.worker.enqueue(second)
        for _ in range(100):                      # 第一个进入 run 并停住
            await asyncio.sleep(0)
            if adapter.started:
                break
        assert adapter.started == [first]

        assert ctx.worker.cancel(first, "pause") == TaskStatus.RUNNING.value
        for _ in range(100):                      # 收尾还没结束，第二个已经开跑
            await asyncio.sleep(0)
            if len(adapter.started) > 1:
                break

        assert adapter.started == [first, second], "暂停中的任务仍占着执行位"
        assert not adapter.release.is_set(), "第一个任务其实还没跑完"
        assert ctx.store.get(second).status == TaskStatus.RUNNING.value

        adapter.release.set()
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001
        runner = ctx.worker._run_task                                # noqa: SLF001
        assert runner is not None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    async def test_failed_provider_control_keeps_public_state(self, ctx):
        class FailingAdapter(_ControlAdapter):
            async def pause(self, task_id: str):
                self.calls.append(f"pause:{task_id}")
                raise RuntimeError("provider pause failed")

        adapter = FailingAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx)
        _mark_running(ctx, task_id)

        assert ctx.worker.cancel(task_id, "pause") == TaskStatus.RUNNING.value
        control = ctx.worker._control_tasks[task_id]  # noqa: SLF001 - inspect scheduled control
        with pytest.raises(RuntimeError, match="provider pause failed"):
            await control

        assert ctx.store.get(task_id).status == TaskStatus.RUNNING.value

    async def test_failed_provider_control_persists_error_message(self, ctx):
        class FailedControlAdapter:
            supports_pause = True

            async def pause(self, task_id: str):
                del task_id
                return SimpleNamespace(
                    status="FAILED",
                    error_code="PAUSE_FAILED",
                    error_message="provider could not checkpoint the current run",
                )

        adapter = FailedControlAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx)
        _mark_running(ctx, task_id)

        assert ctx.worker.cancel(task_id, "pause") == TaskStatus.RUNNING.value
        await ctx.worker._control_tasks[task_id]  # noqa: SLF001 - wait for control result

        task = ctx.store.get(task_id)
        assert task.status == TaskStatus.FAILED.value
        assert task.status_history[-1]["cause"] == "provider could not checkpoint the current run"

    async def test_controls_are_serialized_instead_of_dropped(self, ctx):
        adapter = _ControlAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx)
        _mark_running(ctx, task_id)

        assert ctx.worker.cancel(task_id, "pause") == TaskStatus.RUNNING.value
        assert ctx.worker.cancel(task_id, "terminate") == TaskStatus.RUNNING.value
        control = ctx.worker._control_tasks[task_id]  # noqa: SLF001 - inspect scheduled control

        await asyncio.wait_for(adapter.pause_started.wait(), timeout=1)
        assert adapter.calls == [f"pause:{task_id}"]
        assert ctx.store.get(task_id).status == TaskStatus.RUNNING.value

        adapter.pause_release.set()
        await asyncio.wait_for(adapter.terminate_started.wait(), timeout=1)
        assert adapter.calls == [f"pause:{task_id}", f"terminate:{task_id}"]
        assert ctx.store.get(task_id).status == TaskStatus.PAUSED.value

        adapter.terminate_release.set()
        await control
        assert ctx.store.get(task_id).status == TaskStatus.TERMINATED.value


    def test_provider_control_requires_running_loop(self, ctx):
        adapter = _ControlAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx)
        _mark_running(ctx, task_id)

        with pytest.raises(RsiNotReady):
            ctx.worker.cancel(task_id, "pause")
        assert ctx.store.get(task_id).status == TaskStatus.RUNNING.value


class TestStoreMerge:
    def test_merge_results_lock_protected(self, ctx):
        t = _create(ctx)
        ctx.store.merge_results(t, {"best_score": 0.9, "state_path": "x"})
        task = ctx.store.get(t)
        assert task.config["results"]["best_score"] == 0.9
        assert task.config["results"]["state_path"] == "x"
        # None 值跳过，保留既有值
        ctx.store.merge_results(t, {"best_score": None, "report_path": "r"})
        task = ctx.store.get(t)
        assert task.config["results"]["best_score"] == 0.9
        assert task.config["results"]["report_path"] == "r"


class TestPushScheduling:
    async def test_push_schedules_async_send(self, ctx):
        """F5：async send_push 被调度执行，而非静默丢弃（PR !5798 #5/#59）。"""
        sent = []

        async def async_send(msg):
            sent.append(msg)

        h = RsiAgentServerHandlers(ctx, send_push=async_send, harness_refs_provider=lambda: None)
        h._push("rsi.training.progress", {"task_id": "t"})
        await asyncio.sleep(0.02)
        assert len(sent) == 1
        assert sent[0]["payload"]["event_type"] == "rsi.training.progress"
        assert sent[0]["payload"]["task_id"] == "t"

    async def test_progress_callback_waits_for_async_send(self, ctx):
        """最终进度必须在事件消费完成前完成异步发送。"""
        started = asyncio.Event()
        release = asyncio.Event()

        async def async_send(_msg):
            started.set()
            await release.wait()

        RsiAgentServerHandlers(ctx, send_push=async_send, harness_refs_provider=lambda: None)
        callback = ctx.worker._push_callbacks["rsi.training.progress"]  # noqa: SLF001
        delivery = asyncio.create_task(
            callback(
                "rsi.training.progress",
                "t",
                {"iteration": 5, "total_iterations": 5},
            )
        )

        await asyncio.wait_for(started.wait(), timeout=1)
        assert not delivery.done()
        release.set()
        await delivery

    async def test_completed_status_waits_for_final_progress_delivery(self, ctx):
        """Provider 完成后，COMPLETED 必须晚于最终进度推送。"""
        progress_started = asyncio.Event()
        release = asyncio.Event()

        async def async_send(msg):
            if msg["payload"]["event_type"] == "rsi.training.progress":
                progress_started.set()
                await release.wait()

        RsiAgentServerHandlers(ctx, send_push=async_send, harness_refs_provider=lambda: None)

        class Adapter:
            def build_request(self, task_view, *, resume=False):
                del resume
                return task_view

            async def run(self, request, *, on_event=None):
                await on_event(
                    EngineEvent(
                        family="progress",
                        kind="metric",
                        task_id=request.task_id,
                        payload={
                            "iteration": 5,
                            "total_iterations": 5,
                            "score": None,
                            "baseline": None,
                        },
                    )
                )
                return SimpleNamespace(status="completed")

        ctx.register_adapters({"HARNESS": Adapter()})
        task_id = _create(ctx, "final-progress-order")
        ctx.worker.enqueue(task_id)

        await asyncio.wait_for(progress_started.wait(), timeout=1)
        assert ctx.store.get(task_id).status == TaskStatus.RUNNING.value
        release.set()
        await asyncio.wait_for(ctx.worker._queue.join(), timeout=1)  # noqa: SLF001
        assert ctx.store.get(task_id).status == TaskStatus.COMPLETED.value

        runner = ctx.worker._run_task  # noqa: SLF001
        assert runner is not None
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await runner

    def test_push_sync_send_unchanged(self, ctx):
        sent = []

        def sync_send(msg):
            sent.append(msg)
            return True

        h = RsiAgentServerHandlers(ctx, send_push=sync_send, harness_refs_provider=lambda: None)
        h._push("rsi.training.status.changed", {"task_id": "t"})
        assert len(sent) == 1
        assert sent[0]["payload"]["event_type"] == "rsi.training.status.changed"


class TestProjectorContract:
    def test_derive_progress_unknown_task_raises(self, ctx):
        """F7：真未知任务（无节点也无 metric）抛 404，不再静默返回零值进度。"""
        with pytest.raises(RsiTaskNotFound):
            ctx.projector.derive_progress("rsi-ghost")

    def test_derive_progress_metric_only_ok(self, ctx):
        """P2 链路先收到 metric 事件（root 尚未注册）仍返回进度，不误抛 404。"""
        ctx.projector.on_progress_metric("rsi-t1", {"iteration": 1})
        p = ctx.projector.derive_progress("rsi-t1")
        assert p["iteration"] == 1

    def test_derive_progress_malformed_metric_safe(self, ctx):
        """F10：畸形 metric 载荷不抛 ValueError/TypeError。"""
        ctx.projector.register_root("rsi-t1")
        ctx.projector.on_progress_metric("rsi-t1", {"iteration": "abc", "total_iterations": None})
        p = ctx.projector.derive_progress("rsi-t1")
        assert p["iteration"] == 0
        assert p["total_iterations"] == 0

    def test_node_parent_ref_resolves_depth(self, ctx):
        """F9：非 root 父节点经 _ref_index 反查，树深度 >1（PR !5798 #9）。"""
        ctx.projector.register_root("rsi-t1")
        ctx.projector.on_node_created("rsi-t1", {
            "node": {"ref": "c1", "parent_ref": "root", "outcome": "ADOPTED", "accepted": True},
        })
        child = ctx.projector.on_node_created("rsi-t1", {
            "node": {"ref": "c2", "parent_ref": "c1", "outcome": "REJECTED", "accepted": False},
        })
        assert child is not None
        assert child.parent_id == "N1"
        tree = ctx.projector.derive_tree("rsi-t1")
        assert tree["depth"] == 2


class TestDeleteFailures:
    def test_delete_hides_task_when_rmtree_fails(self, ctx, monkeypatch):
        """任务索引先删除；物理目录清理失败不影响删除结果。"""
        ctx.bind_task_service(harness_refs_provider=lambda: None)
        t = _create(ctx)
        import jiuwenswarm.agents.harness.common.rsi.task_store as ts

        task_dir = ctx.store.task_dir(ctx.store.tasks_root, t)
        task_file = task_dir / "task.json"

        def _boom(*args, **kwargs):
            raise PermissionError("locked")

        with monkeypatch.context() as patch:
            patch.setattr(ts.shutil, "rmtree", _boom)
            assert ctx.task_service.delete({"task_id": t}) == {"ok": True}

        assert not task_file.exists()
        assert ctx.task_service.list({}) == []
        assert task_dir.is_dir()

    def test_delete_suppresses_cleanup_exception_without_logging(self, ctx, monkeypatch):
        """物理目录清理异常直接忽略，不产生日志。"""
        ctx.bind_task_service(harness_refs_provider=lambda: None)
        t = _create(ctx)
        import jiuwenswarm.agents.harness.common.rsi.task_store as ts

        def _boom(*args, **kwargs):
            raise PermissionError("locked")

        def _unexpected_warning(*args, **kwargs):
            raise AssertionError("cleanup failures must not be logged")

        with monkeypatch.context() as patch:
            patch.setattr(ts.shutil, "rmtree", _boom)
            patch.setattr(ts, "logger", SimpleNamespace(warning=_unexpected_warning), raising=False)
            assert ctx.task_service.delete({"task_id": t}) == {"ok": True}

    def test_delete_propagates_task_index_failure(self, ctx, monkeypatch):
        """任务索引删除失败时必须保留错误，避免列表与删除结果不一致。"""
        ctx.bind_task_service(harness_refs_provider=lambda: None)
        t = _create(ctx)
        import jiuwenswarm.agents.harness.common.rsi.task_store as ts

        task_dir = ctx.store.task_dir(ctx.store.tasks_root, t)
        task_file = task_dir / "task.json"
        real_unlink = ts.Path.unlink

        def _boom(path, *args, **kwargs):
            if path == task_file:
                raise PermissionError("index locked")
            return real_unlink(path, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(ts.Path, "unlink", _boom)
            with pytest.raises(PermissionError, match="index locked"):
                ctx.task_service.delete({"task_id": t})

        assert task_file.exists()
        assert [item["task_id"] for item in ctx.task_service.list({})] == [t]

    def test_delete_idempotent_when_dir_already_gone(self, ctx):
        """物理目录清理按 best-effort 处理，正常删除路径保持幂等成功。"""
        ctx.bind_task_service(harness_refs_provider=lambda: None)
        t = _create(ctx)
        ctx.store.mark_active_ref_released(t)
        task_dir = ctx.store.task_dir(ctx.store.tasks_root, t)
        assert task_dir.is_dir()
        # 制造“get 成功但目录已删”的窗口：替换 task.json 后立即删目录不可行，
        # 直接预删目录 → delete 的 get 会抛 NotFound；此分支无独立可测窗口。
        # 验证正常删除路径仍工作。
        assert ctx.task_service.delete({"task_id": t}) == {"ok": True}
        assert not task_dir.exists()


class TestStatusCallback:
    def test_public_setter_registers_callback(self, ctx):
        """F12：set_status_changed_callback 公开注入 P1 钩子（替代直接改私有属性）。"""
        seen = []
        ctx.store.set_status_changed_callback(lambda task_id, old, new: seen.append((task_id, old, new)))
        t = _create(ctx)
        ctx.store.update_status(t, ["CREATED"], "QUEUED", cause="x")
        assert (t, "CREATED", "QUEUED") in seen


class _PaperLikeAdapter:
    """Paper 场景适配器：支持排队暂停，但不支持断点 resume（同 agent-core 桩实现）。"""

    supports_pause = True
    supports_resume = False

    def __init__(self) -> None:
        self.calls: list[str] = []

    def build_request(self, task_view, *, resume: bool = False):
        del resume
        return task_view

    async def run(self, request, *, on_event=None):
        del on_event
        self.calls.append(f"run:{request.task_id}")
        return SimpleNamespace(status="completed")

    async def resume(self, request, *, on_event=None):
        del on_event
        self.calls.append(f"resume:{request.task_id}")
        return SimpleNamespace(status="completed")


class TestResumePauseSource:


    def test_queued_pause_resume_keeps_provider_resume_when_supported(self, ctx):
        """排队暂停 + Provider 支持 resume（harness/program）→ 维持原 resume 路由。"""
        adapter = _ControlAdapter()
        ctx.register_adapters({"HARNESS": adapter})
        task_id = _create(ctx)
        ctx.worker._ensure_runner = lambda: None  # noqa: SLF001
        assert ctx.worker.enqueue(task_id) == TaskStatus.QUEUED.value
        assert ctx.worker.cancel(task_id, "pause") == TaskStatus.PAUSED.value
        assert ctx.worker.resume(task_id) == TaskStatus.QUEUED.value
        assert task_id in ctx.worker._resume_task_ids  # noqa: SLF001

    async def test_presentation_stop_waits_for_runner_then_resumes_once(self, ctx):
        started = asyncio.Event()
        cancelling = asyncio.Event()
        finish_cleanup = asyncio.Event()
        resumed = asyncio.Event()

        class PresentationAdapter:
            supports_resume = True

            def build_request(self, task_view, *, resume=False):
                return task_view

            async def run(self, request, *, on_event=None):
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelling.set()
                    await finish_cleanup.wait()

            async def resume(self, request, *, on_event=None):
                resumed.set()
                return SimpleNamespace(status="completed")

        ctx.register_adapters({"ARTIFACT:PRESENTATION": PresentationAdapter()})
        task_id = "ppt-stop"
        ctx.store.create(RsiTask(task_id, "PPT", "ARTIFACT", "CREATED", utcnow_iso(), artifact_type="PRESENTATION"))
        try:
            ctx.worker.enqueue(task_id)
            await asyncio.wait_for(started.wait(), 2)
            assert ctx.worker.cancel(task_id, "pause") == "RUNNING"
            await asyncio.wait_for(cancelling.wait(), 2)
            assert ctx.store.get(task_id).stop_state == "stopping"
            with pytest.raises(RsiTaskStateConflict):
                ctx.worker.resume(task_id)
            assert ctx.worker.cancel(task_id, "pause") == "RUNNING"
            finish_cleanup.set()
            await asyncio.wait_for(ctx.worker._queue.join(), 2)
            task = ctx.store.get(task_id)
            assert (task.status, task.stop_state) == ("PAUSED", "stopped")
            assert ctx.worker.resume(task_id) == "QUEUED"
            assert ctx.worker.resume(task_id) == "QUEUED"
            await asyncio.wait_for(resumed.wait(), 2)
            await asyncio.wait_for(ctx.worker._queue.join(), 2)
            assert ctx.store.get(task_id).stop_state is None
        finally:
            finish_cleanup.set()
            await ctx.worker.aclose()

