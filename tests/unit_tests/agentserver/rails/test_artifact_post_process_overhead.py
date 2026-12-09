# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""工具生成文件后的处理：只读命令跳过、静默期按需等待、扩展分同步/后台、读取记录同步。"""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails import task_execution_rail as ter
from jiuwenswarm.extensions.hook_event import AgentServerHookEvents
from jiuwenswarm.extensions.registry import ExtensionRegistry


@pytest.mark.parametrize("command", [
    "ls -la && cat a.txt | grep foo",
    "git status",
    "git diff HEAD~1 -- src",
    "Get-ChildItem . | Select-String foo",
    "cat a.txt 2>&1",
    "ls missing 2>/dev/null; pwd",
    "find . -name '*.py'",
    "/usr/bin/head -n 5 a.txt",
    "(ls >nul)",
    "dir > NUL && cd ..",
    "ls &>/dev/null; pwd",
    "gci 2>$null | select-string foo",
    "tree -L 2 --noreport",
    "git log --oneline -5",
])
def test_readonly_commands(command):
    assert ter.is_readonly_exec_command({"command": command}) is True


@pytest.mark.parametrize("command", [
    "",
    "echo hi > a.txt",
    "cat a.txt >> b.txt",
    "find . -name '*.tmp' -delete",
    "find . -exec rm {} ;",
    "python gen.py",
    "sed -i s/a/b/ f.txt",
    "sort a.txt -o b.txt",
    "ls | tee out.txt",
    "cat $(ls)",
    "cat `ls`",
    "FOO=1 ls",
    "git checkout main",
    "git diff --output=patch.diff",
    "tree -o out.txt",
    "tree -oout.txt",
    "tree -ao out.txt",
    "git diff -oout.txt",
    "echo hi > nul.txt",
    "ls > /dev/null.log",
    "ls &>/dev/null.log",
    "cat a > $null.txt",
    "ls >&1x",
    "sleep 5; ls",
    "Get-Content a | Set-Content b",
])
def test_non_readonly_commands(command):
    assert ter.is_readonly_exec_command({"command": command}) is False


def test_readonly_accepts_json_string_args():
    assert ter.is_readonly_exec_command('{"command": "ls -la"}') is True
    assert ter.is_readonly_exec_command(None) is False


@pytest.mark.parametrize("command,expected", [
    ("python gen.py", False),
    ("npm run build && ls dist 2>&1", False),
    ("cmd >out.log 2>&1", False),
    ("python server.py &", True),
    ("nohup python job.py", True),
    ("Start-Process python -ArgumentList job.py", True),
    ("", True),
])
def test_background_writer_detection(command, expected):
    assert ter.exec_command_may_leave_background_writer({"command": command}) is expected


def test_readonly_bash_skips_baseline_scan(tmp_path, monkeypatch):
    def _no_scan(*_args, **_kwargs):
        raise AssertionError("read-only command must not snapshot the workspace")

    monkeypatch.setattr(ter, "_snapshot_workspace", _no_scan)
    detection = ter.detect_artifact_paths(
        "bash",
        {"command": "ls -la"},
        f"{tmp_path / 'listed.txt'}",
        workspace_base=tmp_path,
        baseline={},
    )
    assert detection.paths == []
    assert detection.baseline_snapshot is None
    assert detection.baseline_scan_failed is False


def test_readonly_invoke_tool_bash_skips_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(ter, "_snapshot_workspace", lambda *_a, **_k: pytest.fail("scanned"))
    detection = ter.detect_artifact_paths(
        "invoke_tool",
        {"tool_name": "bash", "arguments": {"command": "cat a.txt"}},
        {"result": "ok"},
        workspace_base=tmp_path,
        baseline={},
    )
    assert detection.paths == []


@pytest.mark.asyncio
async def test_baseline_not_built_for_readonly_command(tmp_path, monkeypatch):
    monkeypatch.setattr(ter, "_snapshot_workspace", lambda *_a, **_k: pytest.fail("scanned"))
    state = ter.WorkspaceBaselineState()
    await state.ensure("bash", {"command": "ls"}, log_prefix="[t]", workspace_base=tmp_path)
    assert state.snapshot is None and state.disabled is False


def _no_sleep(_seconds):
    raise AssertionError("must not wait")


def test_finalize_without_settle_wait_never_sleeps(tmp_path, monkeypatch):
    fresh = tmp_path / "fresh.txt"
    fresh.write_text("x")
    monkeypatch.setattr(ter.time, "sleep", _no_sleep)
    result = ter._finalize_candidates(
        [str(fresh), str(tmp_path / "gone.tmp")], settle_wait=False,
    )
    assert result == [str(fresh)]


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


class _FakeRegistry:
    def __init__(self, handlers):
        self._handlers = handlers
        self.callback_framework = SimpleNamespace(
            callbacks={event: [object()] for event in handlers},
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
