# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""工具生成文件后的处理：静默期只轮询刚改过的文件、扩展分同步/后台。"""

from __future__ import annotations

import asyncio
import os
import time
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


def _no_sleep(_seconds):
    raise AssertionError("must not wait")


def test_finalize_skips_wait_for_files_already_quiet(tmp_path, monkeypatch):
    old = tmp_path / "old.txt"
    old.write_text("x")
    past = time.time() - 5
    os.utime(old, (past, past))
    monkeypatch.setattr(ter.time, "sleep", _no_sleep)
    assert ter._finalize_candidates([str(old)]) == [str(old)]


def test_finalize_waits_only_remaining_quiet_period(tmp_path, monkeypatch):
    fresh = tmp_path / "fresh.txt"
    fresh.write_text("x")
    recent = time.time() - 0.3
    os.utime(fresh, (recent, recent))
    slept: list[float] = []
    monkeypatch.setattr(ter.time, "sleep", slept.append)
    assert ter._finalize_candidates([str(fresh)]) == [str(fresh)]
    assert slept and slept[0] <= ter.STABLE_INTERVAL_S - 0.2 + 0.05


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
