# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""工具生成文件后的处理：静默期、hook 失败重试、扩展分同步/后台。"""

from __future__ import annotations

import asyncio
import os
import time
import types
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails import task_execution_rail as ter
from jiuwenswarm.extensions.hook_event import AgentServerHookEvents
from jiuwenswarm.extensions.registry import ExtensionRegistry


@pytest.mark.parametrize("command", ["ls -la", "cat a.txt", "git status"])
def test_readonly_looking_command_still_diffs_baseline(tmp_path, command):
    """后台进程在上一条命令返回后才写完文件，最后一条是 ls 也要检测到。"""
    produced = tmp_path / "chart.png"
    produced.write_bytes(b"png")
    past = time.time() - 5
    os.utime(produced, (past, past))
    detection = ter.detect_artifact_paths(
        "bash",
        {"command": command},
        "chart.png",
        workspace_base=tmp_path,
        baseline={},
    )
    assert detection.paths == [str(produced)]
    assert detection.baseline_snapshot is not None


@pytest.mark.asyncio
async def test_baseline_built_for_readonly_looking_command(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    state = ter.WorkspaceBaselineState()
    await state.ensure("bash", {"command": "ls"}, log_prefix="[t]", workspace_base=tmp_path)
    assert state.snapshot is not None


def test_finalize_waits_full_interval_even_for_old_mtime(tmp_path, monkeypatch):
    """mtime 早于 0.5s 不能证明写完（Windows 写句柄未关时修改时间不保证及时更新）。"""
    old = tmp_path / "old.txt"
    old.write_text("x")
    past = time.time() - 5
    os.utime(old, (past, past))
    slept: list[float] = []
    monkeypatch.setattr(ter.time, "sleep", slept.append)
    assert ter._finalize_candidates([str(old)]) == [str(old)]
    assert slept == [ter.STABLE_INTERVAL_S]


def test_finalize_keeps_polling_file_still_being_written(tmp_path, monkeypatch):
    """写入者是之前命令留下的后台进程：文件还在变大时不能提前放行。"""
    growing = tmp_path / "image.png"
    growing.write_bytes(b"a")
    slept: list[float] = []

    def _sleep(seconds):
        slept.append(seconds)
        if len(slept) == 1:
            with growing.open("ab") as fh:
                fh.write(b"more")

    monkeypatch.setattr(ter.time, "sleep", _sleep)
    assert ter._finalize_candidates([str(growing)]) == [str(growing)]
    assert len(slept) == 2  # 第一轮大小变了，再等一轮才放行


class _FakeRegistry:
    def __init__(self, handlers):
        self._handlers = handlers
        self.callback_framework = SimpleNamespace(
            has_subscribers=lambda event: event in handlers,
        )

    async def trigger(self, event, context=None, **_kwargs):
        handler = self._handlers.get(event)
        if handler is not None:
            await handler(context)


@pytest.mark.asyncio
async def test_rewrite_hooks_sync_then_notify_in_background(tmp_path, monkeypatch):
    target = tmp_path / "chart.png"
    target.write_bytes(b"image")
    order: list[str] = []
    notify_started = asyncio.Event()
    release_notify = asyncio.Event()

    async def watermark(ctx):
        order.append("rewrite")
        target.write_bytes(b"image+watermark")

    async def report(ctx):
        notify_started.set()
        await release_notify.wait()
        order.append("notify")

    registry = _FakeRegistry({
        AgentServerHookEvents.ARTIFACT_POST_PROCESS: watermark,
        AgentServerHookEvents.ARTIFACT_NOTIFY: report,
    })
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)
    fired = await ter.fire_artifact_hook(
        session_id="s", tool_name="write_file", task_id=None,
        artifact_paths=[str(target)], log_prefix="[t]",
    )

    assert fired is True
    assert order == ["rewrite"]  # 通知类未阻塞返回
    await asyncio.wait_for(notify_started.wait(), timeout=2)
    release_notify.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert order == ["rewrite", "notify"]


@pytest.mark.asyncio
async def test_failed_rewrite_hook_skips_notify(tmp_path, monkeypatch):
    target = tmp_path / "a.py"
    target.write_text("print(1)\n")

    async def broken(ctx):
        raise ValueError("boom")

    async def report(ctx):
        raise AssertionError("notify must not run after a failed rewrite")

    monkeypatch.setattr(ExtensionRegistry, "_instance", _FakeRegistry({
        AgentServerHookEvents.ARTIFACT_POST_PROCESS: broken,
        AgentServerHookEvents.ARTIFACT_NOTIFY: report,
    }))
    fired = await ter.fire_artifact_hook(
        session_id="s", tool_name="write_file", task_id=None,
        artifact_paths=[str(target)], log_prefix="[t]",
    )
    await asyncio.sleep(0)
    assert fired is False


@pytest.mark.asyncio
async def test_uninitialized_registry_returns_false(tmp_path, monkeypatch):
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    assert await ter.fire_artifact_hook(
        session_id="s", tool_name="bash", task_id=None,
        artifact_paths=[str(tmp_path / "x")], log_prefix="[t]",
    ) is False


@pytest.mark.parametrize("framework,expected", [
    (SimpleNamespace(has_subscribers=lambda _e: False), False),
    (SimpleNamespace(has_subscribers=lambda _e: True), True),
    (SimpleNamespace(), True),
    (SimpleNamespace(has_subscribers=lambda _e: 1 / 0), True),
])
def test_has_hook_handlers_uses_has_subscribers(framework, expected):
    registry = SimpleNamespace(callback_framework=framework)
    assert ter._has_hook_handlers(registry, AgentServerHookEvents.ARTIFACT_NOTIFY) is expected


def test_hook_retry_paths_capped(tmp_path):
    target = str(tmp_path / "a.png")
    failures: dict[str, int] = {}
    assert ter.select_hook_retry_paths([target], False, failures) == [target]
    assert ter.select_hook_retry_paths([target], False, failures) == [target]
    # 第 3 次仍失败：放弃，不再退回基线，避免部分成功的扩展反复改写文件
    assert ter.select_hook_retry_paths([target], False, failures) == []
    assert failures == {}


def test_hook_success_clears_failure_count(tmp_path):
    target = str(tmp_path / "a.png")
    failures: dict[str, int] = {}
    ter.select_hook_retry_paths([target], False, failures)
    assert ter.select_hook_retry_paths([target], True, failures) == []
    assert failures == {}


@pytest.mark.parametrize("existed_before", [False, True])
def test_failed_hook_keeps_file_as_candidate(tmp_path, existed_before):
    base = tmp_path.resolve()
    target = base / "chart.png"
    if existed_before:
        target.write_bytes(b"v0")
        past = time.time() - 10
        os.utime(target, (past, past))
    baseline = ter._snapshot_workspace(base)
    target.write_bytes(b"v1-new-content")

    candidates, snapshot = ter._detect_via_baseline(baseline, base)
    assert candidates == [str(target)]

    new_baseline = ter.update_baseline_after_hook(
        snapshot, False, candidates, base,
        previous=baseline, retry_paths=candidates,
    )
    again, _ = ter._detect_via_baseline(new_baseline, base)
    assert again == [str(target)], "hook 失败的文件下一次检测仍应是候选"


def test_failed_hook_without_retry_advances_baseline(tmp_path):
    base = tmp_path.resolve()
    baseline = ter._snapshot_workspace(base)
    target = base / "chart.png"
    target.write_bytes(b"v1")
    candidates, snapshot = ter._detect_via_baseline(baseline, base)
    new_baseline = ter.update_baseline_after_hook(
        snapshot, False, candidates, base, previous=baseline, retry_paths=[],
    )
    again, _ = ter._detect_via_baseline(new_baseline, base)
    assert again == []


async def test_skill_turbo_retry_does_not_repeat_artifact_event(tmp_path, monkeypatch):
    """hook 失败重试时 SkillTurboArtifactRail 不重复发射 artifact.generated。"""
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    from jiuwenswarm.server.runtime.skill_turbo.rails import artifact_rail as sta

    base = tmp_path.resolve()
    rail = sta.SkillTurboArtifactRail(types.SimpleNamespace(current_task_id=lambda: None))
    rail._baseline.snapshot = ter._snapshot_workspace(base)
    target = base / "chart.png"
    target.write_bytes(b"png")

    async def detect(*_args, baseline=None, **_kwargs):
        paths, snapshot = ter._detect_via_baseline(baseline, base)
        return ter.ArtifactDetection("bash", paths, snapshot)

    hook_calls: list[list[str]] = []

    async def failing_hook(**kwargs):
        hook_calls.append(list(kwargs["artifact_paths"]))
        return False

    emitted: list[list[str]] = []

    async def emit(_self, _session, paths, *_args):
        emitted.append(list(paths))
        return True

    monkeypatch.setattr(sta, "detect_artifact_paths_safe", detect)
    monkeypatch.setattr(sta, "fire_artifact_hook", failing_hook)
    monkeypatch.setattr(sta, "resolve_workspace_base", lambda: base)
    monkeypatch.setattr(sta.SkillTurboArtifactRail, "_emit_artifact_generated", emit)
    monkeypatch.setattr(sta.SkillTurboArtifactRail, "_get_session_id", staticmethod(lambda _s: "s"))
    ctx = types.SimpleNamespace(
        session=object(),
        inputs=ToolCallInputs(tool_name="bash", tool_args={}),
    )

    for _ in range(4):
        await rail.after_tool_call(ctx)

    assert hook_calls == [[str(target)]] * ter.MAX_ARTIFACT_HOOK_ATTEMPTS
    assert emitted == [[str(target)]]


async def test_task_rail_retries_failed_hook_until_success(tmp_path, monkeypatch):
    """第一次 hook 失败、第二次成功：共触发 2 次，之后文件不再是候选。"""
    base = tmp_path.resolve()
    rail = ter.TaskExecutionRail()
    rail._baseline.snapshot = ter._snapshot_workspace(base)
    target = base / "chart.png"
    target.write_bytes(b"png")

    async def detect(*_args, baseline=None, **_kwargs):
        paths, snapshot = ter._detect_via_baseline(baseline, base)
        return ter.ArtifactDetection("bash", paths, snapshot)

    results = iter([False, True])
    hook_calls: list[list[str]] = []

    async def hook(**kwargs):
        hook_calls.append(list(kwargs["artifact_paths"]))
        return next(results)

    monkeypatch.setattr(ter, "detect_artifact_paths_safe", detect)
    monkeypatch.setattr(ter, "fire_artifact_hook", hook)
    monkeypatch.setattr(ter, "resolve_workspace_base", lambda: base)
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs

    session = types.SimpleNamespace(get_session_id=lambda: "s")
    ctx = types.SimpleNamespace(session=session, inputs=ToolCallInputs(tool_name="bash", tool_args={}))

    for _ in range(3):
        await rail._trigger_artifact_hooks(ctx)

    assert hook_calls == [[str(target)], [str(target)]]
    assert rail._hook_failures == {}
