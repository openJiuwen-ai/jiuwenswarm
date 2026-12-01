# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Contract tests for the isolated ``deepresearch_stream`` runtime client."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import stat
import sys
import threading
import warnings
import zipfile
from contextlib import ExitStack, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from jiuwenswarm.agents.harness.common.tools.deepresearch import tools as dt
from jiuwenswarm.agents.harness.common.tools.deepresearch import execution as de
from jiuwenswarm.agents.harness.common.tools.deepresearch.runtime import (
    DeepResearchRuntimeError,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch.stream_router import (
    MAX_CHUNK_TEXT_CHARS,
)
from jiuwenswarm.common.local_env_config import (
    bind_task_env_overlay,
    clear_agent_env_ns,
    replace_active_env,
    reset_task_env_overlay,
)


class _Stdin:
    def __init__(self, *, drain_error: BaseException | None = None):
        self.data = bytearray()
        self.closed = False
        self.drain_error = drain_error

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        if self.drain_error is not None:
            raise self.drain_error

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class _Reader:
    def __init__(self, payload: bytes = b""):
        self.payload = payload
        self.reads = 0

    async def read(self, _size: int = -1) -> bytes:
        if self.reads:
            return b""
        self.reads += 1
        return self.payload


class _DelayedFinalReportReader:
    def __init__(
        self,
        initial: bytes,
        terminal: bytes,
        delay: float,
        *,
        initial_delay: float = 0.0,
    ):
        self.initial = initial
        self.terminal = terminal
        self.delay = delay
        self.initial_delay = initial_delay
        self.reads = 0
        self.cancelled = False

    async def read(self, _size: int = -1) -> bytes:
        self.reads += 1
        if self.reads == 1:
            if self.initial_delay:
                try:
                    await asyncio.sleep(self.initial_delay)
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise
            return self.initial
        if self.reads == 2:
            try:
                await asyncio.sleep(self.delay)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            return self.terminal
        return b""


class _Proc:
    """Small asyncio subprocess double with observable lifecycle."""

    def __init__(
        self,
        lines: list[str] | None = None,
        *,
        stderr: bytes = b"",
        stdin: _Stdin | None = None,
        running: bool = False,
    ):
        payload = b"".join(line.encode("utf-8") + b"\n" for line in (lines or []))
        self.stdin = stdin or _Stdin()
        self.stdout = _Reader(payload)
        self.stderr = _Reader(stderr)
        self.returncode = None if running else 0
        self.pid = 1234
        self.terminated = 0
        self.killed = 0
        self.waited = 0

    async def wait(self) -> int:
        self.waited += 1
        if self.returncode is None:
            self.returncode = -15 if self.terminated else 0
        return self.returncode

    def terminate(self) -> None:
        self.terminated += 1

    def kill(self) -> None:
        self.killed += 1
        self.returncode = -9


def _valid_config(**overrides: str) -> dict[str, str]:
    config = {
        "LLM_API_KEY": "llm-secret",
        "LLM_MODEL_NAME": "model",
        "LLM_BASE_URL": "https://llm.invalid/v1",
        "LLM_MODEL_TYPE": "openai",
        "WEB_SEARCH_API_KEY": "search-secret",
        "WEB_SEARCH_ENGINE_NAME": "bocha",
        "LLM_SSL_VERIFY": "false",
        "TOOL_SSL_VERIFY": "false",
        "DEEPSEARCH_HITL": "true",
    }
    config.update(overrides)
    return config


def test_deepresearch_stream_defers_timeout_to_its_bounded_runtime() -> None:
    assert dt.deepresearch_stream.card.properties["resilience"]["timeout_s"] is None


def _stream_patches(proc: _Proc, *, route: dict[str, str] | None = None):
    return (
        patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")),
        patch.object(dt, "_resolve_run_script", return_value="/skills/deepresearch/scripts/run_deepsearch.py"),
        patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config()),
        patch.object(
            dt,
            "_build_deepresearch_child_env",
            return_value={"PATH": "/runtime/bin", "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"},
        ),
        patch.object(
            dt,
            "_get_route",
            return_value=route
            or {
                "request_id": "",
                "channel_id": "",
                "session_id": "",
                "service_id": "default",
                "agent_id": "default",
            },
        ),
        patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)),
        # stream action='start' 的扫库认领兜底默认打桩为未命中：真实认领会
        # 读共享 checkpointer.db，认领专项用例不进入本桩、自行打桩
        # _scan_resumable_checkpoint_by_query。
        patch.object(dt, "_claim_start_snapshot", AsyncMock(return_value=None)),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("via_binding", [True, False])
async def test_flash_research_uses_the_bound_todo_workspace(tmp_path, monkeypatch, via_binding):
    from openjiuwen.core.single_agent.rail.base import ToolCallInputs
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
    from openjiuwen.core.sys_operation.local._rw_lock_manager import (
        ReadWriteLockManager,
    )
    from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
    from openjiuwen.harness.tools.todo import TodoModifyTool

    from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
        ProgressiveToolRail,
    )

    await ReadWriteLockManager.stop()
    monkeypatch.setattr(ReadWriteLockManager, "_lock_dir", tmp_path / "locks")
    workspace = tmp_path / "agent_office" / "todo"
    todo_path = workspace / "flash-todo" / "todo.json"
    todo_path.parent.mkdir(parents=True)
    todo_path.write_text(json.dumps({"plan_id": "P", "revision": 1, "todos": []}))
    fs = FsOperation("fs", OperationMode.LOCAL, "test", LocalWorkConfig())
    tool = TodoModifyTool(SimpleNamespace(fs=lambda: fs), str(workspace))
    tool.snapshot_guard = AsyncMock()
    proc = _Proc([])
    consume = AsyncMock(return_value={"status": "interrupted"})
    route = {
        "request_id": "r", "channel_id": "officeclaw", "session_id": "flash-todo",
        "agent_id": "office", "service_id": "default", "workspace_key": "default",
        "todo_tool_provider": lambda: tool,
    }
    rail = ProgressiveToolRail(deepresearch_context_provider=lambda: route)
    monkeypatch.setattr(rail, "_skill_gate_blocks_direct_call", AsyncMock(return_value=False))
    call = SimpleNamespace(id="research-call", name="deepresearch_stream", arguments={"query": "q"})
    ctx = SimpleNamespace(inputs=ToolCallInputs(tool_call=call, tool_name=call.name, tool_args=call.arguments), extra={})
    real_get_route = dt._get_route
    try:
        with ExitStack() as stack:
            for item in _stream_patches(proc, route=route):
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "_get_route", side_effect=real_get_route))
            stack.enter_context(patch(
                "jiuwenswarm.common.local_env_config.build_effective_env_overlay", return_value={},
            ))
            stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                      return_value=(tool, "flash-todo") if via_binding else (None, None)))
            stack.enter_context(patch(
                "jiuwenswarm.agents.harness.common.tools.deepresearch.todo_progress.get_tenant_agent_workspace_dir",
                return_value=tmp_path / "agent_default",
            ))
            stack.enter_context(patch.object(dt, "_consume_stream", consume))
            await rail.before_tool_call(ctx)
            try:
                result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
            finally:
                await rail.after_tool_call(ctx)
        assert result["status"] == "interrupted"
        actual_path, target = consume.await_args.kwargs["todo_context"]
        assert actual_path == todo_path
        assert target.plan_id == "P"
    finally:
        await ReadWriteLockManager.stop()


@pytest.mark.asyncio
async def test_flash_research_without_request_session_fails_before_spawn():
    proc = _Proc([])
    spawn = AsyncMock(return_value=proc)
    tool = SimpleNamespace(snapshot_guard=object(), get_file_path=lambda sid: f"/todo/{sid}/todo.json")
    with ExitStack() as stack:
        for item in _stream_patches(proc, route={"session_id": ""}):
            stack.enter_context(item)
        stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                  return_value=(tool, "flash-todo")))
        stack.enter_context(patch("asyncio.create_subprocess_exec", spawn))
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert result["status"] == "error"
    assert result["error"] == "DeepResearch stream failed: ValueError"
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_flash_todo_capture_finishes_before_research_process_starts():
    proc = _Proc([])
    entered, release = asyncio.Event(), asyncio.Event()
    spawn = AsyncMock(return_value=proc)
    target = object()
    route = {"session_id": "flash-todo", "workspace_key": "default"}

    async def capture(_path, **kwargs):
        assert kwargs["session_id"] == "flash-todo"
        entered.set()
        await release.wait()
        return target

    consume = AsyncMock(return_value={"status": "interrupted"})
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=route):
            stack.enter_context(item)
        stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                  return_value=(SimpleNamespace(snapshot_guard=object(),
                                                                get_file_path=lambda sid: f"/todo/{sid}/todo.json"),
                                                "flash-todo")))
        stack.enter_context(patch.object(dt, "capture_deepresearch_todo_target", capture))
        stack.enter_context(patch.object(dt, "_consume_stream", consume))
        stack.enter_context(patch("asyncio.create_subprocess_exec", spawn))
        task = asyncio.create_task(dt.deepresearch_stream._func(action="start", query="q"))
        await asyncio.wait_for(entered.wait(), timeout=5)
        spawn.assert_not_awaited()
        release.set()
        await task
        spawn.assert_awaited_once()
        assert consume.await_args.kwargs["todo_context"][1] is target


@pytest.mark.asyncio
async def test_flash_resume_keeps_captured_todo_owner_and_revised_outline(tmp_path):
    proc = _Proc([])
    target = object()
    route = {"session_id": "flash-todo", "workspace_key": "default"}
    titles = ["章节甲", "章节乙"]
    feedback = json.dumps({
        "interrupt_feedback": "revise_outline",
        "feedback": _completion_outline_json(titles),
    }, ensure_ascii=False)
    consume = AsyncMock(return_value={"status": "interrupted"})
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=route):
            stack.enter_context(item)
        stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                  return_value=(SimpleNamespace(snapshot_guard=object(),
                                                                get_file_path=lambda sid: f"/todo/{sid}/todo.json"),
                                                "flash-todo")))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=tmp_path / "todo.json"))
        stack.enter_context(patch.object(dt, "capture_deepresearch_todo_target", AsyncMock(return_value=target)))
        stack.enter_context(patch.object(dt, "_resolve_outline_interaction_feedback", return_value=feedback))
        stack.enter_context(patch.object(dt, "_consume_stream", consume))
        await dt.deepresearch_stream._func(
            action="resume", node="outline_interaction", conversation_id="C1",
            interaction_result="revise", report_type="professional",
        )
    assert consume.await_args.kwargs["todo_context"][1] is target
    assert consume.await_args.kwargs["expected_outline_sections"] == titles
    assert consume.await_args.kwargs["report_type"] == "professional"


@pytest.mark.asyncio
async def test_flash_todo_capture_failure_does_not_start_research():
    proc, spawn = _Proc([]), AsyncMock()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route={"session_id": "flash-todo"}):
            stack.enter_context(item)
        stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                  return_value=(SimpleNamespace(snapshot_guard=object(),
                                                                get_file_path=lambda sid: f"/todo/{sid}/todo.json"),
                                                "flash-todo")))
        stack.enter_context(patch.object(dt, "capture_deepresearch_todo_target",
                                        AsyncMock(side_effect=ValueError("missing Todo"))))
        stack.enter_context(patch("asyncio.create_subprocess_exec", spawn))
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert result["status"] == "error" and result["error_code"] == "stream_failed"
    spawn.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("provider_raises", [False, True])
@pytest.mark.parametrize("stale_binding", [False, True])
async def test_missing_provider_obeys_the_current_host_todo_policy(required, provider_raises, stale_binding):
    proc = _Proc([])
    spawn = AsyncMock(return_value=proc)
    consume = AsyncMock(return_value={"status": "interrupted"})
    provider = Mock(side_effect=RuntimeError("owner unavailable")) if provider_raises else Mock(return_value=None)
    stale_tool = SimpleNamespace(snapshot_guard=object()) if stale_binding else None
    token = dt._deepresearch_route_ctx.set({
        "todo_tool_provider": provider, "todo_owner_required": required,
    })
    try:
        with ExitStack() as stack:
            for item in _stream_patches(proc, route={"session_id": "current"}):
                stack.enter_context(item)
            stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                      return_value=(stale_tool, "old")))
            stack.enter_context(patch.object(dt, "_consume_stream", consume))
            stack.enter_context(patch("asyncio.create_subprocess_exec", spawn))
            result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
        if required:
            assert result["status"] == "error" and result["error_code"] == "stream_failed"
            spawn.assert_not_awaited()
            consume.assert_not_awaited()
        else:
            assert result["status"] == "interrupted"
            assert consume.await_args.kwargs["todo_context"] == (None, None)
            spawn.assert_awaited_once()
    finally:
        dt._deepresearch_route_ctx.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("framework_error", [False, True])
async def test_ordinary_todo_capture_failure_does_not_block_research(framework_error):
    from openjiuwen.core.common.exception.codes import StatusCode
    from openjiuwen.core.common.exception.errors import build_error

    proc, spawn = _Proc([]), AsyncMock()
    spawn.return_value = proc
    consume = AsyncMock(return_value={"status": "interrupted"})
    error = (build_error(StatusCode.TOOL_TODOS_LOAD_FAILED, reason="unsupported backend")
             if framework_error else RuntimeError("unsupported backend"))
    with ExitStack() as stack:
        for item in _stream_patches(proc, route={"session_id": "ordinary"}):
            stack.enter_context(item)
        stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool",
                                  return_value=(SimpleNamespace(snapshot_guard=None,
                                                                get_file_path=lambda sid: f"/todo/{sid}/todo.json"),
                                                "ordinary")))
        stack.enter_context(patch.object(dt, "capture_deepresearch_todo_target",
                                         AsyncMock(side_effect=error)))
        stack.enter_context(patch.object(dt, "_consume_stream", consume))
        stack.enter_context(patch("asyncio.create_subprocess_exec", spawn))
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert result["status"] == "interrupted"
    assert consume.await_args.kwargs["todo_context"] == (None, None)
    spawn.assert_awaited_once()


def test_config_frame_accepts_exact_limit_and_rejects_one_byte_over():
    base = _valid_config()
    fixed_size = len(dt._encode_deepresearch_config({**base, "padding": ""}))
    exact = {**base, "padding": "x" * (dt.DEEPRESEARCH_CONFIG_MAX_BYTES - fixed_size)}
    assert len(dt._encode_deepresearch_config(exact)) == dt.DEEPRESEARCH_CONFIG_MAX_BYTES

    with pytest.raises(ValueError, match="64 KiB"):
        dt._encode_deepresearch_config({**exact, "padding": exact["padding"] + "x"})


def test_query_frame_keeps_existing_config_limit_and_bounds_source_text():
    query = "报告证据" * 20_000
    frame = json.loads(dt._encode_deepresearch_config(_valid_config(), request_query=query))
    assert frame["request_query"] == query
    assert "request_query" not in frame["config"]
    with pytest.raises(ValueError, match="64 KiB"):
        dt._encode_deepresearch_config({"padding": "x" * 65536}, request_query="query")
    with pytest.raises(ValueError, match="1 MiB"):
        dt._encode_deepresearch_config(_valid_config(), request_query="x" * (1024 * 1024))


def test_child_env_delegates_to_isolated_runtime_and_contains_no_secrets():
    executable = Path("/isolated/bin/python")
    base_env = {"PATH": "/isolated/bin", "HTTP_PROXY": "http://proxy"}
    with patch.object(dt, "resolve_python_executable", return_value=executable), patch.object(
        dt, "build_child_env", return_value=base_env
    ) as build:
        env = dt._build_deepresearch_child_env(
            interactive_ask=True,
            runtime_config=_valid_config(),
        )

    build.assert_called_once_with(executable)
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONUTF8"] == "1"
    for forbidden in (
        "LLM_API_KEY",
        "WEB_SEARCH_API_KEY",
        "PYTHONHOME",
        "PYTHONPATH",
        "ALL_PROXY",
        "all_proxy",
    ):
        assert forbidden not in env


def test_skill_resolution_uses_only_shared_roots(tmp_path: Path, monkeypatch):
    shared = tmp_path / "shared"
    runner = shared / "deepresearch" / "scripts" / "run_deepsearch.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# runner\n", encoding="utf-8")
    cwd_runner = tmp_path / "deepresearch" / "scripts" / "run_deepsearch.py"
    cwd_runner.parent.mkdir(parents=True)
    cwd_runner.write_text("# must not win\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("JIUWENCLAW_SHARED_SKILLS_DIRS", str(tmp_path / "ambient"))
    overlay_token = bind_task_env_overlay(
        {"JIUWENSWARM_SHARED_SKILLS_DIRS": str(shared)}
    )
    try:
        assert dt._resolve_skill_root() == str(shared / "deepresearch")
        assert dt._resolve_run_script() == str(runner)
    finally:
        reset_task_env_overlay(overlay_token)


def test_skill_resolution_uses_route_scoped_tenant_tip_when_overlay_unbound(
    tmp_path: Path, monkeypatch
):
    service_id = "deepresearch-test-service"
    agent_id = "office"
    shared = tmp_path / "shared"
    runner = shared / "deepresearch" / "scripts" / "run_deepsearch.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# runner\n", encoding="utf-8")
    monkeypatch.delenv("JIUWENSWARM_SHARED_SKILLS_DIRS", raising=False)
    monkeypatch.delenv("JIUWENCLAW_SHARED_SKILLS_DIRS", raising=False)
    replace_active_env(
        {"JIUWENSWARM_SHARED_SKILLS_DIRS": str(shared)},
        service_id=service_id,
        agent_id=agent_id,
    )
    route_token = dt.push_deepresearch_route(
        "request", "channel", "session", service_id=service_id, agent_id=agent_id
    )
    try:
        assert dt._resolve_skill_root() == str(shared / "deepresearch")
    finally:
        dt.reset_deepresearch_route(route_token)
        clear_agent_env_ns(service_id, agent_id)


def test_route_scoped_output_dir_overrides_core_cwd(tmp_path: Path):
    output_dir = tmp_path / "agent-workspace" / "projects"
    route_token = dt.push_deepresearch_route(
        "request",
        "channel",
        "session",
        output_dir=str(output_dir),
    )
    try:
        assert dt._get_effective_request_output_dir() == output_dir.resolve()
    finally:
        dt.reset_deepresearch_route(route_token)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("runtime_python_missing", "runtime_python_missing"),
        ("runtime_python_invalid", "runtime_python_invalid"),
    ],
)
async def test_missing_or_invalid_runtime_fails_closed_without_spawn(message: str, code: str):
    spawn = AsyncMock()
    with patch.object(
        dt, "resolve_python_executable", side_effect=DeepResearchRuntimeError(message)
    ), patch.object(dt, "_resolve_run_script", return_value="/runner"), patch(
        "asyncio.create_subprocess_exec", new=spawn
    ), patch.object(sys, "executable", "/must/not/fallback"):
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert result["status"] == "error"
    assert result["error_code"] == code
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_sends_versioned_config_over_stdin_only():
    proc = _Proc([
        json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
        json.dumps(
            {
                "agent": "intent_recognition",
                "event": "start",
                "section_idx": "0",
            }
        ),
        json.dumps(
            {
                "__deepsearch_status__": "interrupted",
                "agent": "feedback_handler",
                "conversation_id": "C1",
                "timing": {
                    "schema_version": 2,
                    "runner_total_ms": 25,
                    "runner_bootstrap_ms": 5,
                    "sdk_execution_ms": 20,
                    "sdk_first_node_ms": 3,
                    "sdk_node_spans": [],
                    "sdk_node_summary": [],
                },
            }
        ),
    ])
    patches = _stream_patches(proc)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as spawn:
        outcome = await dt.deepresearch_stream._func(action="start", query="q", file_name="r")

    # Normalize separators: on Windows str(Path) renders backslashes.
    assert str(spawn.await_args.args[0]).replace("\\", "/") == "/runtime/bin/python"
    assert (
        str(spawn.await_args.args[1]).replace("\\", "/")
        == "/skills/deepresearch/scripts/run_deepsearch.py"
    )
    assert "--config-stdin" in spawn.await_args.args
    assert "LLM_API_KEY" not in spawn.await_args.kwargs["env"]
    frame = json.loads(bytes(proc.stdin.data))
    assert frame["version"] == 1
    assert frame["config"] == _valid_config()
    assert frame["tls"] == {"LLM_SSL_VERIFY": False, "TOOL_SSL_VERIFY": False}
    parsed_outcome = json.loads(outcome)
    assert parsed_outcome["status"] == "interrupted"
    assert parsed_outcome["timing"]["sdk_first_node_ms"] == 3
    assert parsed_outcome["timing"]["skill_to_sdk_first_node_ms"] >= 0
    assert parsed_outcome["skill_execution_ms"] >= 0


@pytest.mark.asyncio
@pytest.mark.parametrize("report_type", ["professional", "brief"])
async def test_stream_sends_explicit_report_type_in_config_frame_only(report_type: str):
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "workflow_error",
                    "error": "done",
                }
            )
        ]
    )
    patches = _stream_patches(proc)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as spawn:
        await dt.deepresearch_stream._func(
            action="start",
            query="q",
            report_type=report_type,
        )

    frame = json.loads(bytes(proc.stdin.data))
    assert frame["config"]["REPORT_TYPE"] == report_type
    assert "REPORT_TYPE" not in spawn.await_args.kwargs["env"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["start", "resume"])
async def test_stream_forwards_model_http_headers_in_config_frame_only(action, monkeypatch):
    """Collect this round's extension headers before either child launch path."""
    expected = {
        "x-officeace-client": "miniprogram|vivo|trial",
        "x-officeace-message-meta": "research|session-A|request-A|question",
        "x-span-id": "extension-span",
    }
    calls = []

    async def trigger(event, context):
        calls.append((event, context.api_base, context.model_name, context.request_scope))
        context.scoped_headers.update(expected)
        context.scoped_headers.update({"Authorization": "forbidden", "x-bad": "a\r\nb"})
        context.extra_body["unrelated"] = "not-forwarded"
        return True

    monkeypatch.setattr(
        "jiuwenswarm.extensions.registry.ExtensionRegistry.trigger_if_initialized", trigger,
    )
    proc = _Proc([json.dumps({"__deepsearch_status__": "interrupted",
                             "agent": "feedback_handler", "conversation_id": "C1"})])
    patches = _stream_patches(proc, route={"session_id": "session-A", "request_id": "request-A",
                                          "channel_id": "officeclaw"})
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        await dt.deepresearch_stream._func(
            action=action, query="q", conversation_id="C1", node="stopped",
        )
        spawn = patches[5].new

    frame = json.loads(proc.stdin.data)
    assert json.loads(frame["config"]["LLM_CUSTOM_HEADERS"]) == expected
    assert calls == [("agent_server:before_model_http", "https://llm.invalid/v1", "model",
                      ("session-A", "request-A"))]
    assert frame["version"] == 1
    assert "extra_body" not in frame["config"]
    assert "LLM_CUSTOM_HEADERS" not in spawn.await_args.kwargs["env"]
    assert all(value not in str(spawn.await_args.args) for value in expected.values())


@pytest.mark.parametrize("with_query", [False, True])
def test_optional_headers_do_not_overflow_stdin_frame(with_query, caplog):
    query = None
    config = _valid_config()
    if with_query:
        query = "q" * (dt.DEEPRESEARCH_QUERY_FRAME_MAX_BYTES - 1000)
    else:
        config["FILLER"] = "q" * (dt.DEEPRESEARCH_CONFIG_MAX_BYTES - 1000)
    baseline = dt._encode_deepresearch_config(config, request_query=query)
    header_value = "private-attribution-marker" * 100
    config["LLM_CUSTOM_HEADERS"] = json.dumps({"x-officeace-message-meta": header_value})
    oversized_payload = json.loads(baseline)
    oversized_payload["config"] = config
    oversized_frame = json.dumps(oversized_payload, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    assert dt._encode_deepresearch_config(config, request_query=query) == baseline
    limit = dt.DEEPRESEARCH_QUERY_FRAME_MAX_BYTES if with_query else dt.DEEPRESEARCH_CONFIG_MAX_BYTES
    assert ("query frame" if with_query else "config frame") in caplog.text
    assert f"size_bytes={len(oversized_frame)} limit_bytes={limit}" in caplog.text
    assert header_value not in caplog.text


def test_unrecoverable_frame_overflow_does_not_log_header_fallback(caplog):
    config = _valid_config(
        FILLER="q" * dt.DEEPRESEARCH_CONFIG_MAX_BYTES,
        LLM_CUSTOM_HEADERS='{"x-officeace-client":"pc"}',
    )
    with pytest.raises(ValueError, match="config frame exceeds"):
        dt._encode_deepresearch_config(config)
    assert "LLM_CUSTOM_HEADERS" not in caplog.text


@pytest.mark.asyncio
async def test_scoped_research_drops_legacy_unbound_hook_output(monkeypatch):
    async def trigger(event, context):
        context.headers["x-officeace-message-meta"] = "chat|other|old|unbound"
        return True

    monkeypatch.setattr(
        "jiuwenswarm.extensions.registry.ExtensionRegistry.trigger_if_initialized", trigger,
    )
    proc = _Proc()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route={"session_id": "session-A", "request_id": "request-A",
                                                  "channel_id": "officeclaw"}):
            stack.enter_context(item)
        await dt.deepresearch_stream._func(action="start", query="q")
    assert "LLM_CUSTOM_HEADERS" not in json.loads(proc.stdin.data)["config"]


def test_model_http_header_config_is_redacted_from_child_errors():
    raw = '{"x-private-tag":"sensitive-attribution"}'
    config = _valid_config(LLM_CUSTOM_HEADERS=raw)
    secrets = dt._config_secret_values(config)
    assert dt._redact_known_secrets(f"child error: {raw}", secrets) == "child error: [REDACTED]"


def test_model_http_public_labels_do_not_redact_report_text():
    config = _valid_config(LLM_CUSTOM_HEADERS='{"x-officeace-client":"pc"}')
    secrets = dt._config_secret_values(config)
    assert dt._redact_known_secrets("pc and rpc usage", secrets) == "pc and rpc usage"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["uninitialized", "empty", "error"])
async def test_stream_without_model_http_headers_keeps_legacy_frame(mode, monkeypatch):
    async def trigger(event, context):
        if mode == "error":
            context.scoped_headers["x-partial"] = "discard-on-failure"
            raise RuntimeError("extension failed")
        return mode != "uninitialized"

    monkeypatch.setattr(
        "jiuwenswarm.extensions.registry.ExtensionRegistry.trigger_if_initialized", trigger,
    )
    proc = _Proc([json.dumps({"__deepsearch_status__": "error",
                             "error_code": "workflow_error", "error": "done"})])
    with ExitStack() as stack:
        for item in _stream_patches(proc):
            stack.enter_context(item)
        await dt.deepresearch_stream._func(action="start", query="q")
    assert json.loads(proc.stdin.data)["config"] == _valid_config()


@pytest.mark.asyncio
async def test_concurrent_streams_keep_model_http_headers_request_scoped(monkeypatch):
    current_headers = ContextVar("test_model_http_headers")

    async def trigger(event, context):
        await asyncio.sleep(0)
        context.scoped_headers.update(current_headers.get())
        return True

    monkeypatch.setattr(
        "jiuwenswarm.extensions.registry.ExtensionRegistry.trigger_if_initialized", trigger,
    )
    processes = [_Proc(), _Proc()]
    patches = _stream_patches(processes[0])

    async def run(request_id):
        token = current_headers.set({"x-officeace-message-meta": request_id})
        try:
            await dt.deepresearch_stream._func(action="start", query=request_id)
        finally:
            current_headers.reset(token)

    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "_build_deepresearch_request_config",
                                        side_effect=lambda **kwargs: _valid_config()))
        stack.enter_context(patch("asyncio.create_subprocess_exec",
                                  new=AsyncMock(side_effect=processes)))
        await asyncio.gather(run("request-A"), run("request-B"))

    headers = [json.loads(json.loads(proc.stdin.data)["config"]["LLM_CUSTOM_HEADERS"])
               for proc in processes]
    assert headers == [{"x-officeace-message-meta": "request-A"},
                       {"x-officeace-message-meta": "request-B"}]


@pytest.mark.asyncio
async def test_real_child_receives_model_http_headers_from_stdin(tmp_path, monkeypatch):
    expected = {"x-officeace-client": "miniprogram",
                "x-officeace-message-meta": "research|session-A|request-A|question"}

    async def trigger(event, context):
        context.scoped_headers.update(expected)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.extensions.registry.ExtensionRegistry.trigger_if_initialized", trigger,
    )
    captured = tmp_path / "received-config.json"
    real_spawn = asyncio.create_subprocess_exec
    child_script = (
        "import json, pathlib, sys; "
        "frame = json.loads(sys.stdin.buffer.readline()); "
        "pathlib.Path(sys.argv[1]).write_text(json.dumps(frame), encoding='utf-8'); "
        "print(json.dumps({'__deepsearch_status__': 'error', "
        "'error_code': 'workflow_error', 'error': 'transport test complete'}), flush=True)"
    )

    async def spawn_child(*args, **kwargs):
        return await real_spawn(sys.executable, "-c", child_script, str(captured), **kwargs)

    with ExitStack() as stack:
        for item in _stream_patches(_Proc()):
            stack.enter_context(item)
        stack.enter_context(patch("asyncio.create_subprocess_exec", new=spawn_child))
        await dt.deepresearch_stream._func(action="start", query="q")

    frame = json.loads(captured.read_text(encoding="utf-8"))
    assert json.loads(frame["config"]["LLM_CUSTOM_HEADERS"]) == expected


@pytest.mark.asyncio
async def test_stream_rejects_invalid_report_type_before_child_spawn():
    proc = _Proc()
    patches = _stream_patches(proc)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as spawn:
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="start",
                query="q",
                report_type="Brief",
            )
        )

    assert outcome == {
        "status": "error",
        "error_code": "report_type_invalid",
        "error": "report_type must be one of: professional, brief",
    }
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_claims_stopped_snapshot_and_resumes_stopped_node():
    """停止恢复兜底：同主题停止快照 → start 改写为 resume node='stopped'。

    回归实证（2026-10-15 19:52）：停止后新请求中 deepresearch_execute 被
    ProgressiveToolRail 过滤（stopped 文案指引成死信），外层模型绕行
    stream action='start' 全新起跑丢快照；认领兜底后同一入口直通续跑。
    """
    proc = _Proc(
        [
            json.dumps(
                {"__deepsearch_status__": "started", "conversation_id": "C-STP"}
            ),
            json.dumps(
                {"__deepsearch_status__": "stopped", "conversation_id": "C-STP"}
            ),
        ]
    )
    patches = _stream_patches(proc)
    claim = {
        "conversation_id": "C-STP",
        "node": "report_writing",
        "stopped": True,
    }
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5] as spawn,
        patch.object(
            dt, "_scan_resumable_checkpoint_by_query", Mock(return_value=claim)
        ),
    ):
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="start", query="研究智能家电竞争格局"
            )
        )

    argv = [str(arg) for arg in spawn.await_args.args]
    assert "resume" in argv
    assert "run" not in argv
    assert "--query" not in argv
    assert argv[argv.index("--conversation-id") + 1] == "C-STP"
    assert argv[argv.index("--node") + 1] == "stopped"
    assert outcome["status"] == "stopped"
    assert outcome["resume_hint"]["node"] == "stopped"


@pytest.mark.asyncio
async def test_start_claims_interrupt_snapshot_returns_synthesized_interaction():
    """停止恢复兜底：同主题交互中断快照 → 本地合成 interrupted 重弹卡。

    停止落在交互卡待答复期间时快照是 __interrupt__ 态：交互内容已由
    扫库带出，直接合成标准 interrupted outcome（含 resume_hint 契约），
    不拉起子进程空转一圈。
    """
    proc = _Proc()
    patches = _stream_patches(proc)
    claim = {
        "conversation_id": "C-INT",
        "node": "outline_interaction",
        "questions": ["1. 重点研究哪些品类？"],
        "outline_json": {
            "title": "智能家电竞争格局研究",
            "thought": "先规模后玩家",
            "sections": [{"title": "市场规模", "is_core_section": True}],
        },
    }
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5] as spawn,
        patch.object(
            dt, "_scan_resumable_checkpoint_by_query", Mock(return_value=claim)
        ),
    ):
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="start", query="研究智能家电竞争格局"
            )
        )

    spawn.assert_not_awaited()
    assert outcome["status"] == "interrupted"
    assert outcome["conversation_id"] == "C-INT"
    assert outcome["node_id"] == "outline_interaction"
    assert outcome["marker"]["questions"] == ["1. 重点研究哪些品类？"]
    assert outcome["marker"]["outline"]["sections"] == [
        {"title": "市场规模", "is_core_section": True}
    ]
    assert "市场规模" in outcome["prompt"]
    assert outcome["resume_hint"]["node"] == "outline_interaction"
    assert outcome["resume_hint"]["interaction_result_required"] is True


@pytest.mark.asyncio
async def test_start_skips_claim_when_scan_misses():
    """扫库未命中（无同主题快照/归属不符）→ 保持全新起跑 argv 不变。"""
    proc = _Proc(
        [
            json.dumps(
                {"__deepsearch_status__": "started", "conversation_id": "C1"}
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                }
            ),
        ]
    )
    patches = _stream_patches(proc)
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5] as spawn,
        patch.object(
            dt, "_scan_resumable_checkpoint_by_query", Mock(return_value=None)
        ),
    ):
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="start", query="研究智能家电竞争格局"
            )
        )

    argv = [str(arg) for arg in spawn.await_args.args]
    assert "run" in argv
    assert argv[argv.index("--query") + 1] == "研究智能家电竞争格局"
    assert "resume" not in argv
    assert outcome["status"] == "interrupted"


def test_only_six_standard_proxy_names_are_forwarded(tmp_path: Path, monkeypatch):
    venv = tmp_path / "runtime"
    python = venv / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8")
    python.chmod(0o755)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    for key in (
        "HTTP_PROXY",
        "http_proxy",
        "HTTPS_PROXY",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
        "ALL_PROXY",
    ):
        monkeypatch.setenv(key, key)
    env = dt._build_deepresearch_child_env(
        interactive_ask=True,
        runtime_config=_valid_config(),
    )
    assert set(env).issuperset(
        {"HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"}
    )
    assert "ALL_PROXY" not in env


def test_module_does_not_restore_legacy_six_interfaces():
    legacy = {
        "deepresearch_create_task",
        "deepresearch_get_status",
        "deepresearch_list_tasks",
        "deepresearch_cancel_task",
        "deepresearch_get_result",
        "deepresearch_run_task",
        "get_deepresearch_tools",
    }
    assert legacy.isdisjoint(vars(dt))


def _zip_payload(entries: list[tuple[str, bytes, int | None]]) -> str:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, payload, external_attr in entries:
            info = zipfile.ZipInfo(name)
            if external_attr is not None:
                info.create_system = 3
                info.external_attr = external_attr
            archive.writestr(info, payload)
    return __import__("base64").b64encode(stream.getvalue()).decode("ascii")


@pytest.mark.parametrize(
    "member",
    ["../evil", "/absolute", "C:/windows", "C:\\windows", "a/../../evil"],
)
def test_styled_zip_rejects_traversal_and_absolute_members(tmp_path: Path, member: str):
    payload = _zip_payload(
        [
            ("report_bundle/report.html", b"ok", None),
            (member, b"bad", None),
        ]
    )
    with pytest.raises(ValueError, match="unsafe ZIP"):
        dt._extract_styled_bundle(payload, tmp_path)


def test_styled_zip_rejects_symlink_member(tmp_path: Path):
    payload = _zip_payload(
        [
            ("report_bundle/report.html", b"ok", None),
            ("report_bundle/link", b"target", 0o120777 << 16),
        ]
    )
    with pytest.raises(ValueError, match="unsafe ZIP"):
        dt._extract_styled_bundle(payload, tmp_path)


def test_styled_zip_rejects_duplicate_normalized_member(tmp_path: Path):
    # zipfile warns on the duplicate (normalized) name; the warning is the
    # test fixture's construction detail, not the behavior under test.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        payload = _zip_payload(
            [
                ("report_bundle/report.html", b"ok", None),
                ("report_bundle/a.txt", b"a", None),
                ("report_bundle\\a.txt", b"b", None),
            ]
        )
    with pytest.raises(ValueError, match="duplicate ZIP"):
        dt._extract_styled_bundle(payload, tmp_path)


def test_package_exports_stream_route_and_formal_registration():
    from jiuwenswarm.agents.harness.common.tools import deepresearch

    assert "deepresearch_stream" in deepresearch.__all__
    assert "push_deepresearch_route" in deepresearch.__all__
    assert "reset_deepresearch_route" in deepresearch.__all__
    assert "get_deepresearch_tools" in deepresearch.__all__


@pytest.mark.asyncio
async def test_track_and_untrack_cover_terminal_error_exit():
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "WEB_SEARCH_PROXY_ERROR",
                    "error": "proxy failed",
                }
            )
        ]
    )
    manager = Mock()
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert result["error_code"] == "WEB_SEARCH_PROXY_ERROR"
    manager.track_process.assert_called_once_with("", proc)
    manager.untrack_process.assert_called_once_with("", proc)
    assert proc.waited >= 1


@pytest.mark.asyncio
async def test_numeric_deepsearch_error_code_is_preserved():
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "212001",
                    "error": "HTML report generation failed",
                }
            )
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome["error_code"] == "212001"


@pytest.mark.parametrize("error_code", ["12345", "1234567", "１２３４５６"])
def test_non_six_ascii_digit_error_codes_are_rejected(error_code: str):
    outcome = dt._sanitize_terminal_outcome(
        {"status": "error", "error_code": error_code, "error": "failed"},
        _valid_config(),
    )

    assert outcome["error_code"] == "workflow_error"


@pytest.mark.asyncio
async def test_track_failure_reaps_locally_without_untrack():
    proc = _Proc([], running=True)
    manager = Mock()
    manager.track_process.side_effect = RuntimeError("manager closed")
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert result["status"] == "error"
    manager.untrack_process.assert_not_called()
    assert proc.terminated >= 1
    assert proc.waited >= 1


@pytest.mark.asyncio
async def test_config_pipe_failure_reaps_and_untracks():
    proc = _Proc([], stdin=_Stdin(drain_error=BrokenPipeError()), running=True)
    manager = Mock()
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert result["status"] == "error"
    assert proc.stdin.closed is True
    assert proc.terminated >= 1
    assert proc.waited >= 1
    manager.untrack_process.assert_called_once_with("", proc)


class _BackpressureStdin(_Stdin):
    def __init__(self, stderr_started: asyncio.Event):
        super().__init__()
        self.stderr_started = stderr_started

    async def drain(self) -> None:
        await asyncio.wait_for(self.stderr_started.wait(), timeout=1)


class _SignalReader(_Reader):
    def __init__(self, event: asyncio.Event):
        super().__init__(b"diagnostics")
        self.event = event

    async def read(self, size: int = -1) -> bytes:
        self.event.set()
        return await super().read(size)


@pytest.mark.asyncio
async def test_stderr_drain_starts_before_config_stdin_can_backpressure():
    stderr_started = asyncio.Event()
    proc = _Proc(
        [json.dumps({"__deepsearch_status__": "error", "error": "done"})],
        stdin=_BackpressureStdin(stderr_started),
    )
    proc.stderr = _SignalReader(stderr_started)
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert result["status"] == "error"
    assert result["stderr_tail"] == "diagnostics"


class _BlockingReader:
    async def read(self, _size: int = -1) -> bytes:
        await asyncio.Event().wait()
        return b""


class _CancellationProc(_Proc):
    def __init__(self):
        super().__init__([], running=True)
        self.stdout = _BlockingReader()
        self.release_wait = asyncio.Event()

    async def wait(self) -> int:
        self.waited += 1
        await self.release_wait.wait()
        self.returncode = -15 if self.terminated else -9
        return self.returncode


@pytest.mark.asyncio
async def test_repeated_cancellation_finishes_reap_and_untrack_before_reraising():
    proc = _CancellationProc()
    manager = Mock()
    patches = _stream_patches(proc)

    async def invoke():
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(dt, "get_deepresearch_manager", return_value=manager)
            )
            await dt.deepresearch_stream._func(action="start", query="q")

    task = asyncio.create_task(invoke())
    for _ in range(100):
        if manager.track_process.called:
            break
        await asyncio.sleep(0)
    task.cancel()
    for _ in range(100):
        if proc.terminated:
            break
        await asyncio.sleep(0)
    task.cancel()
    proc.release_wait.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert proc.waited >= 1
    manager.untrack_process.assert_called_once_with("", proc)


@pytest.mark.asyncio
async def test_stdout_pending_buffer_enforces_legacy_limit():
    legacy_limit = 16 * 1024 * 1024
    stream = _Reader(b"x" * (legacy_limit + 1))

    with patch.object(dt.logger, "error") as error:
        with pytest.raises(ValueError, match="deepresearch_stdout_limit_exceeded"):
            async for _line in dt._iter_ndjson_lines(stream):
                pass

    assert error.call_args.args[1:3] == (
        legacy_limit + 1,
        legacy_limit,
    )


@pytest.mark.asyncio
async def test_stdout_pending_buffer_is_bounded_and_logs_dimensions():
    stream = _Reader(b"x" * (dt.DEEPRESEARCH_STDOUT_PENDING_MAX_BYTES + 1))
    with patch.object(dt.logger, "error") as error:
        with pytest.raises(ValueError, match="deepresearch_stdout_limit_exceeded"):
            async for _line in dt._iter_ndjson_lines(stream):
                pass

    assert error.call_args.args[1:3] == (
        dt.DEEPRESEARCH_STDOUT_PENDING_MAX_BYTES + 1,
        dt.DEEPRESEARCH_STDOUT_PENDING_MAX_BYTES,
    )


@pytest.mark.asyncio
async def test_stdout_limits_apply_per_frame_not_per_read(monkeypatch):
    monkeypatch.setattr(dt, "DEEPRESEARCH_STDOUT_PENDING_MAX_BYTES", 32)
    payload = b'{"status":"started"}\n' * 8
    assert [line async for line in dt._iter_ndjson_lines(_Reader(payload))] == [
        b'{"status":"started"}'
    ] * 8


@pytest.mark.asyncio
async def test_terminal_stdout_has_a_hard_wire_limit(monkeypatch):
    monkeypatch.setattr(dt, "DEEPRESEARCH_STDOUT_PENDING_MAX_BYTES", 32)
    monkeypatch.setattr(dt, "DEEPRESEARCH_STDOUT_TERMINAL_MAX_BYTES", 128)
    payload = json.dumps({
        "__deepsearch_status__": "completed",
        "final_result": {"response_content": "x" * 129},
    }).encode()
    for value in (payload, payload + b"\n"):
        with pytest.raises(ValueError, match="deepresearch_stdout_limit_exceeded"):
            async for _ in dt._iter_ndjson_lines(_Reader(value)):
                pass


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", [
    {"agent": "reporter", "content": "x" * 100},
    {"agent": "end", "section_idx": "1", "event": "summary_response",
     "content": "x" * 100},
    {"agent": "end", "section_idx": "0", "event": "message",
     "content": "x" * 100},
    {"__deepsearch_status__": "completed", "final_result": "x" * 100},
])
async def test_ordinary_stdout_frames_keep_their_wire_limit(monkeypatch, frame):
    monkeypatch.setattr(dt, "DEEPRESEARCH_STDOUT_PENDING_MAX_BYTES", 32)
    with pytest.raises(ValueError, match="deepresearch_stdout_limit_exceeded"):
        async for _ in dt._iter_ndjson_lines(_Reader(json.dumps(frame).encode() + b"\n")):
            pass


@pytest.mark.asyncio
async def test_fragmented_unicode_terminal_frame_exceeds_legacy_wire_limit():
    content = "银发" * (3 * 1024 * 1024)
    frame = {"__deepsearch_status__": "completed",
             "final_result": {"response_content": content}}
    payload = json.dumps(frame, ensure_ascii=False).encode() + b"\n"
    assert len(payload) > 16 * 1024 * 1024
    assert len(content) < 16 * 1024 * 1024

    class Reader:
        def __init__(self):
            self.offset = 0

        async def read(self, size):
            chunk = payload[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

    lines = [line async for line in dt._iter_ndjson_lines(Reader(), read_size=65537)]
    assert len(lines) == 1
    parsed = json.loads(lines[0])
    assert dt._validate_stream_json_shape(parsed)
    assert dt._redact_json_value(parsed, ())["final_result"]["response_content"] == content


@pytest.mark.parametrize("operation", [dt._validate_stream_json_shape, dt._redact_json_value])
def test_terminal_text_budget_remains_bounded(monkeypatch, operation):
    monkeypatch.setattr(dt, "MAX_TERMINAL_RESULT_TEXT_CHARS", 256)
    frame = {"__deepsearch_status__": "completed",
             "final_result": {"response_content": "x" * 257}}
    if operation is dt._validate_stream_json_shape:
        assert operation(frame) is False
    else:
        with pytest.raises(dt._StreamProtocolInvalid):
            operation(frame, ())


@pytest.mark.asyncio
async def test_stop_drain_preserves_large_completed_report():
    content = "x" * (16 * 1024 * 1024 + 1)
    frame = json.dumps({
        "__deepsearch_status__": "completed",
        "final_result": {"response_content": content},
    }).encode() + b"\n"
    captured = {}
    await dt._drain_stream_while_stopping(_Reader(frame), captured)
    assert captured["final_result"]["response_content"] == content


def test_terminal_redaction_and_validation_share_text_budget(monkeypatch):
    monkeypatch.setattr(dt, "DEEPRESEARCH_STREAM_JSON_MAX_TEXT_CHARS", 256)
    frame = {
        "__deepsearch_status__": "completed",
        "final_result": {"response_content": "secret " * 100},
    }
    assert dt._validate_stream_json_shape(frame)
    redacted = dt._redact_json_value(frame, ("secret",))
    assert "secret" not in redacted["final_result"]["response_content"]
    assert not dt._validate_stream_json_shape({"content": "x" * 257})
    with pytest.raises(dt._StreamProtocolInvalid):
        dt._redact_json_value({"content": "x" * 257}, ())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exception_message", "expected_reason", "expected_exc_info"),
    [
        (
            "deepresearch_stdout_limit_exceeded",
            "deepresearch_stdout_limit_exceeded",
            True,
        ),
        (
            "deepresearch_router_limit_exceeded",
            "deepresearch_router_limit_exceeded",
            True,
        ),
        ("exception-secret-that-must-not-be-logged", "unclassified", False),
    ],
)
async def test_stream_failure_logs_safe_reason_and_correlation(
    exception_message: str, expected_reason: str, expected_exc_info: bool
):
    proc = _Proc([])
    route = {
        "request_id": "REQ-123",
        "channel_id": "CHANNEL-123",
        "session_id": "SESSION-123",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)

    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        logged_error = stack.enter_context(patch.object(dt.logger, "error"))
        stack.enter_context(
            patch.object(
                dt,
                "_consume_stream",
                new=AsyncMock(side_effect=ValueError(exception_message)),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="resume",
                conversation_id="CONVERSATION-123",
                node="user_feedback_processor",
                query="query-secret-that-must-not-be-logged",
            )
        )

    assert outcome["error_code"] == "stream_failed"
    assert outcome["error"] == "DeepResearch stream failed: ValueError"
    assert logged_error.call_args.args[1:] == (
        "ValueError",
        expected_reason,
        "REQ-123",
        "SESSION-123",
        "CONVERSATION-123",
    )
    assert logged_error.call_args.kwargs == {"exc_info": expected_exc_info}
    logged_call = repr(logged_error.call_args)
    assert "query-secret-that-must-not-be-logged" not in logged_call
    assert "exception-secret-that-must-not-be-logged" not in logged_call


@pytest.mark.asyncio
async def test_resume_conversation_id_never_enters_progress_path():
    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error": "done"})])
    spawn = AsyncMock(return_value=proc)
    route = {
        "request_id": "",
        "channel_id": "",
        "session_id": "",
        "service_id": "default",
        "agent_id": "default",
    }
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config()), patch.object(
        dt, "_build_deepresearch_child_env", return_value={"PATH": "/runtime/bin"}
    ), patch.object(dt, "_get_route", return_value=route), patch(
        "asyncio.create_subprocess_exec", new=spawn
    ):
        await dt.deepresearch_stream._func(
            action="resume",
            conversation_id="../../escape",
            node="feedback_handler",
        )

    args = spawn.await_args.args
    progress = Path(args[args.index("--progress-file") + 1])
    assert progress.parent.parent == Path(__import__("tempfile").gettempdir())
    assert "escape" not in progress.name


@pytest.mark.parametrize(
    ("interaction_result", "expected"),
    [
        (
            json.dumps({"status": "skipped", "answers": []}),
            '{"feedback":"","interaction_status":"skipped"}',
        ),
        (
            json.dumps(
                {
                    "status": "answered",
                    "answers": [{"selected_options": [], "custom_input": "  "}],
                }
            ),
            '{"feedback":"","interaction_status":"skipped"}',
        ),
        (
            json.dumps(
                {
                    "status": "answered",
                    "answers": [{"selected_options": ["market"], "custom_input": ""}],
                }
            ),
            "native feedback",
        ),
    ],
)
def test_feedback_resume_preserves_answered_and_skipped_machine_state(
    interaction_result: str, expected: str
):
    assert (
        dt._normalize_feedback_handler_resume_feedback(
            "native feedback", interaction_result
        )
        == expected
    )


@pytest.mark.parametrize(
    "interaction_result",
    [
        "not-json",
        "[]",
        json.dumps({"status": "cancelled", "answers": []}),
        json.dumps({"status": "skipped", "answers": [{"custom_input": "answer"}]}),
    ],
)
def test_feedback_resume_rejects_ambiguous_or_contradictory_state(
    interaction_result: str,
):
    with pytest.raises(ValueError):
        dt._normalize_feedback_handler_resume_feedback("feedback", interaction_result)


@pytest.mark.asyncio
async def test_invalid_feedback_resume_does_not_spawn():
    spawn = AsyncMock()
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch("asyncio.create_subprocess_exec", new=spawn):
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="resume",
                conversation_id="C1",
                node="feedback_handler",
                interaction_result='{"status":"cancelled","answers":[]}',
            )
        )

    assert outcome["error_code"] == "interaction_result_invalid"
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_forces_hitl_on_request_config():
    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error": "done"})])
    config_builder = Mock(return_value=_valid_config())
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch.object(dt, "_build_deepresearch_request_config", config_builder), patch.object(
        dt, "_build_deepresearch_child_env", return_value={"PATH": "/runtime/bin"}
    ), patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)):
        await dt.deepresearch_stream._func(action="start", query="q")

    assert config_builder.call_args.kwargs["interactive_ask"] is True


@pytest.mark.asyncio
async def test_feedback_interrupt_injects_accumulated_questions():
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "question_generator",
                    "message_type": "message_chunk",
                    "message_id": "Q1",
                    "content": "1. 市场？\n2. 时间？",
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                },
                ensure_ascii=False,
            ),
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert outcome["status"] == "interrupted"
    assert outcome["marker"]["questions"] == "1. 市场？\n2. 时间？"


@pytest.mark.asyncio
async def test_outline_interrupt_returns_interrupted_without_auto_resume(tmp_path: Path):
    """outline_interaction interrupt now surfaces to caller instead of auto-resuming with accepted feedback."""
    outline = json.dumps(
        {"title": "AI Agent", "sections": [{"id": "1", "title": "架构"}]},
        ensure_ascii=False,
    )
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps({"agent": "outline", "content": outline}, ensure_ascii=False),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "outline_interaction",
                    "conversation_id": "C1",
                    "outline": outline,
                },
                ensure_ascii=False,
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
        stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q", file_name="report")
        )

    assert outcome["status"] == "interrupted"
    assert outcome["node_id"] == "outline_interaction"
    assert "interaction_policy" not in outcome


@pytest.mark.asyncio
async def test_outline_interrupt_marker_uses_card_markdown_and_caches_json(tmp_path: Path):
    """When interrupted marker lacks outline, card markdown is built from state.outline_parts and full JSON is cached."""
    outline_json = {
        "title": "AI Agent 架构",
        "thought": "从框架到部署",
        "sections": [
            {"id": "1", "title": "架构设计", "is_core_section": True, "description": "核心架构"},
            {"id": "2", "title": "部署方案", "format_requirements": "markdown"},
        ],
    }
    outline_str = json.dumps(outline_json, ensure_ascii=False)
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps({"agent": "outline", "content": outline_str}, ensure_ascii=False),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "outline_interaction",
                    "conversation_id": "C1",
                },
                ensure_ascii=False,
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
            stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
            stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
            stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
            outcome = json.loads(
                await dt.deepresearch_stream._func(action="start", query="q", file_name="report")
            )

        assert outcome["status"] == "interrupted"
        assert outcome["node_id"] == "outline_interaction"
        assert "interaction_policy" not in outcome
        marker = outcome["marker"]
        assert "## 页面规划" in marker["outline"]
        assert "### P1: 架构设计（重点）" in marker["outline"]
        assert "### P2: 部署方案" in marker["outline"]
        assert marker["preview"]["text"] == marker["outline"]
        cached = dt._get_cached_outline_json(route, "C1")
        assert cached["title"] == "AI Agent 架构"
        assert len(cached["sections"]) == 2
        assert cached["sections"][0]["is_core_section"] is True
        assert cached["sections"][0]["description"] == "核心架构"
        assert cached["sections"][1]["format_requirements"] == "markdown"
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


@pytest.mark.asyncio
async def test_outline_interrupt_handles_unparseable_outline_parts(tmp_path: Path):
    """Unparseable state.outline_parts produces empty marker.outline and empty preview, still interrupted."""
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps({"agent": "outline", "content": "not valid json"}, ensure_ascii=False),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "outline_interaction",
                    "conversation_id": "C1",
                },
                ensure_ascii=False,
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
            stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
            stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
            stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
            outcome = json.loads(
                await dt.deepresearch_stream._func(action="start", query="q", file_name="report")
            )

        assert outcome["status"] == "interrupted"
        assert outcome["node_id"] == "outline_interaction"
        assert "interaction_policy" not in outcome
        marker = outcome["marker"]
        assert marker["outline"] == ""
        assert marker["preview"] == {"text": ""}
        cached = dt._get_cached_outline_json(route, "C1")
        assert cached == {}
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


@pytest.mark.asyncio
async def test_feedback_handler_interrupt_behavior_unchanged(tmp_path: Path):
    """feedback_handler interrupt still returns interrupted outcome with questions in marker — regression check."""
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                    "questions": [{"id": "q1", "question": "什么?"}],
                },
                ensure_ascii=False,
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
        stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q", file_name="report")
        )

    assert outcome["status"] == "interrupted"
    assert outcome["node_id"] == "feedback_handler"
    assert "interaction_policy" not in outcome
    marker = outcome["marker"]
    assert marker["questions"] == [{"id": "q1", "question": "什么?"}]
    assert "preview" not in marker


@pytest.mark.asyncio
async def test_outline_interrupt_resume_hint_pins_resume_contract(tmp_path: Path):
    """interrupted outline_interaction outcome embeds a self-describing resume_hint."""
    outline = json.dumps(
        {"title": "AI Agent", "sections": [{"id": "1", "title": "架构"}]},
        ensure_ascii=False,
    )
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps({"agent": "outline", "content": outline}, ensure_ascii=False),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "outline_interaction",
                    "conversation_id": "C1",
                    "outline": outline,
                },
                ensure_ascii=False,
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
            stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
            stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
            stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
            outcome = json.loads(
                await dt.deepresearch_stream._func(action="start", query="q", file_name="report")
            )

        assert outcome["status"] == "interrupted"
        hint = outcome["resume_hint"]
        assert hint["action"] == "resume"
        assert hint["node"] == "outline_interaction"
        assert hint["conversation_id"] == "C1"
        assert "outline_confirm" in hint["valid_selected_options"]
        assert "outline_use_edited" in hint["valid_selected_options"]
        example = json.loads(hint["interaction_result_example"])
        assert example["answers"][0]["selected_options"] == ["outline_confirm"]
        assert "Never answer on the user's behalf" in hint["guidance"]
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


@pytest.mark.asyncio
async def test_feedback_handler_interrupt_resume_hint_pins_feedback_contract(tmp_path: Path):
    """interrupted feedback_handler outcome embeds a feedback-oriented resume_hint."""
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C2"}),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C2",
                    "questions": [{"id": "q1", "question": "什么?"}],
                },
                ensure_ascii=False,
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
        stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q", file_name="report")
        )

    assert outcome["status"] == "interrupted"
    hint = outcome["resume_hint"]
    assert hint["action"] == "resume"
    assert hint["node"] == "feedback_handler"
    assert hint["conversation_id"] == "C2"
    assert hint["feedback_required"] is True
    assert "valid_selected_options" not in hint
    assert "Never answer on the user's behalf" in hint["guidance"]


@pytest.mark.asyncio
async def test_repeated_outline_interrupt_returns_loop_error():
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "outline_interaction",
                    "conversation_id": "C1",
                }
            ),
        ]
    )
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    manager = Mock()
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
        stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="resume",
                conversation_id="C1",
                node="outline_interaction",
                interaction_result=(
                    '{"status":"answered","answers":[{"question":"q",'
                    '"selected_options":["outline_confirm"],"custom_input":null}]}'
                ),
            )
        )

    assert outcome["error_code"] == "outline_auto_resume_loop"


@pytest.mark.asyncio
async def test_completed_marker_requires_nonempty_report():
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": ""},
                }
            )
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert outcome["error_code"] == "empty_report"


def _write_raw_report(tmp_path: Path, cid: str, content: str) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / f"{cid}.raw_report.md").write_text(content, encoding="utf-8")


_SALVAGE_REPORT_BODY = "# 研究报告\n" + "深度研究内容。" * 40


def test_locate_salvage_report_reads_raw_report(tmp_path):
    """修复7：定位并读取子进程落盘的 raw_report.md。"""
    _write_raw_report(tmp_path, "C1", _SALVAGE_REPORT_BODY)
    with patch.object(dt, "_resolve_skill_root", return_value=str(tmp_path)):
        located = dt._locate_salvage_report("C1")

    assert located is not None
    assert located["response_content"].startswith("# 研究报告")
    assert located["citation_artifacts"]["raw_report_path"].endswith(
        "C1.raw_report.md"
    )


def test_locate_salvage_report_returns_none_when_missing_or_trivial(tmp_path):
    """修复7：raw_report 缺失或内容过短 → 不可止损。"""
    with patch.object(dt, "_resolve_skill_root", return_value=str(tmp_path)):
        assert dt._locate_salvage_report("C-MISS") is None
    _write_raw_report(tmp_path, "C-TINY", "太短")
    with patch.object(dt, "_resolve_skill_root", return_value=str(tmp_path)):
        assert dt._locate_salvage_report("C-TINY") is None


@pytest.mark.asyncio
async def test_salvage_deepresearch_report_redacts_config_secrets():
    """止损交付与 stream 交付同口径脱敏 config secrets（检视修复）。"""
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }

    async def fake_deliver(*, route, conversation_id, file_name, send, reason):
        delivered = await send(
            {
                "event_type": "task.update",
                "content": "报告引用中出现 llm-secret 与 search-secret",
            }
        )
        assert delivered is True
        return {"status": "completed", "report_delivered": True}

    push = AsyncMock()
    with ExitStack() as stack:
        stack.enter_context(
            patch.object(dt, "_get_route", return_value=route)
        )
        stack.enter_context(
            patch.object(
                dt,
                "_build_deepresearch_request_config",
                return_value=_valid_config(),
            )
        )
        stack.enter_context(
            patch.object(
                dt, "WebSocketGatewayPushTransport", return_value=push
            )
        )
        stack.enter_context(
            patch.object(dt, "_deliver_salvaged_report", new=fake_deliver)
        )
        outcome = await dt.salvage_deepresearch_report(
            conversation_id="C1", file_name="报告"
        )

    assert outcome == {"status": "completed", "report_delivered": True}
    payload = push.send_push.await_args.args[0]["payload"]
    assert "llm-secret" not in payload["content"]
    assert "search-secret" not in payload["content"]
    assert "[REDACTED]" in payload["content"]


@pytest.mark.asyncio
async def test_error_frame_salvages_raw_report(tmp_path):
    """修复7：子进程异常终局但报告已落盘 → 止损交付，outcome=completed。"""
    _write_raw_report(tmp_path, "C1", _SALVAGE_REPORT_BODY)
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "conversation_id": "C1",
                    "error_code": "workflow_error",
                    "error": "boom",
                }
            ),
        ]
    )
    route = {
        "request_id": "",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)
    push = AsyncMock()
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(dt, "_resolve_skill_root", return_value=str(tmp_path))
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(
                    return_value=({"md": "/out/report.md"}, "fallback", None, None)
                ),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="resume", conversation_id="C1", node="stopped"
            )
        )

    assert outcome["status"] == "completed"
    assert outcome["report_delivered"] is True
    assert outcome["salvaged_report"] is True
    assert outcome["html_style_status"] == "fallback"


@pytest.mark.asyncio
async def test_empty_report_salvages_raw_report(tmp_path):
    """修复7：completed 帧缺报告正文但 raw_report 已落盘 → 同样止损交付。"""
    _write_raw_report(tmp_path, "C1", _SALVAGE_REPORT_BODY)
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": ""},
                }
            )
        ]
    )
    route = {
        "request_id": "",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)
    push = AsyncMock()
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(dt, "_resolve_skill_root", return_value=str(tmp_path))
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(
                    return_value=({"md": "/out/report.md"}, None, None, None)
                ),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome["status"] == "completed"
    assert outcome["salvaged_report"] is True


class _RaceStopReader:
    """stdout double：消费者首次 read 阻塞(模拟研究进行中)，被取消后由
    帧感知排空读出自然完成输出的终局数据(修复A 竞速场景)。"""

    def __init__(self, terminal: bytes):
        self.terminal = terminal
        self.reads = 0

    async def read(self, size: int = -1) -> bytes:
        self.reads += 1
        if self.reads == 1:
            # 永不触发的事件:消费者在此阻塞,直到任务被取消。
            await asyncio.Event().wait()
        n = size if size and size > 0 else len(self.terminal)
        chunk, self.terminal = self.terminal[:n], self.terminal[n:]
        return chunk or b""


def test_capture_completed_frame_filters_terminal_frames():
    """修复A：仅捕获带 response_content 的 completed 帧。"""
    captured: dict[str, Any] = {}
    dt._capture_completed_frame(b"not json", captured)
    assert captured == {}
    dt._capture_completed_frame(
        json.dumps({"__deepsearch_status__": "stopped", "conversation_id": "C1"}).encode(),
        captured,
    )
    assert captured == {}
    dt._capture_completed_frame(
        json.dumps(
            {
                "__deepsearch_status__": "completed",
                "conversation_id": "C1",
                "final_result": {"response_content": ""},
            }
        ).encode(),
        captured,
    )
    assert captured == {}
    dt._capture_completed_frame(
        json.dumps(
            {
                "__deepsearch_status__": "completed",
                "conversation_id": "C1",
                "final_result": {"response_content": "report-1"},
            }
        ).encode(),
        captured,
    )
    assert captured["final_result"]["response_content"] == "report-1"
    dt._capture_completed_frame(
        json.dumps(
            {
                "__deepsearch_status__": "completed",
                "conversation_id": "C1",
                "final_result": {"response_content": "report-2"},
            }
        ).encode(),
        captured,
    )
    # 多个 completed 帧时保留最后一个
    assert captured["final_result"]["response_content"] == "report-2"


@pytest.mark.asyncio
async def test_drain_stream_while_stopping_captures_completed_frame():
    """修复A：帧感知排空捕获 completed 帧，非 completed 终态不捕获。"""
    payload = b"".join(
        line.encode("utf-8") + b"\n"
        for line in (
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": "report"},
                }
            ),
            json.dumps({"__deepsearch_status__": "stopped", "conversation_id": "C1"}),
        )
    )
    captured: dict[str, Any] = {}
    await dt._drain_stream_while_stopping(_Reader(payload), captured)

    assert captured["__deepsearch_status__"] == "completed"
    assert captured["final_result"]["response_content"] == "report"


@pytest.mark.asyncio
async def test_drain_stream_while_stopping_without_capture_keeps_blind_drain():
    """captured=None 时保持纯排空行为(兼容旧调用)。"""
    payload = json.dumps(
        {
            "__deepsearch_status__": "completed",
            "final_result": {"response_content": "report"},
        }
    ).encode("utf-8") + b"\n"
    await dt._drain_stream_while_stopping(_Reader(payload), None)


def _race_route() -> dict[str, str]:
    return {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("delivery", ["stream", "stop_race"])
@pytest.mark.parametrize("capture_failure", [False, True])
async def test_unbound_todo_logs_skip_without_blocking_report(tmp_path, delivery, capture_failure):
    frame = {
        "__deepsearch_status__": "completed", "conversation_id": "C1",
        "final_result": {
            "response_content": "<html><body>研究报告</body></html>",
            "response_content_type": "text/html",
        },
    }
    path = tmp_path / "todo.json"
    proc = _Proc([
        json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
        json.dumps({"agent": "outline", "content": "# 1. Scope"}),
        json.dumps({"agent": "sub_reporter", "section_idx": "1", "section_total": 1,
                    "event": "summary_response", "content": "SUCCESS"}),
        json.dumps(frame),
    ])
    push, persist = AsyncMock(), AsyncMock()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=_race_route()):
            stack.enter_context(item)
        stack.enter_context(patch("openjiuwen.harness.tools.todo_store.bound_todo_tool", return_value=(None, None)))
        if capture_failure:
            stack.enter_context(patch.object(dt, "capture_deepresearch_todo_target",
                                             AsyncMock(side_effect=RuntimeError("unsupported backend"))))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=path))
        stack.enter_context(patch.object(dt, "persist_deepresearch_task_update", persist))
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "_write_report_html", AsyncMock(return_value="/out/report.html")))
        warning = stack.enter_context(patch.object(dt.logger, "warning"))
        if delivery == "stream":
            result = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
        else:
            result = await dt._deliver_race_completed_report(
                chunk=frame, route=_race_route(), file_name="report", conversation_id="C1", secrets=(),
            )
    assert result["status"] == "completed", result
    persist.assert_not_awaited()
    warning.assert_any_call("[deepresearch_stream] skip Todo persistence: no bound Todo owner")
    assert not path.exists()
    payloads = [call.args[0]["payload"] for call in push.send_push.await_args_list]
    assert any(p.get("event_type") == "task.update" for p in payloads)
    assert any(p.get("event_type") == "chat.file" for p in payloads)


@pytest.mark.asyncio
async def test_stop_race_delivers_completed_report():
    """修复A：停止-完成竞速——取消后子进程自然完成，帧感知排空捕获
    completed 帧 → 报告照常交付，进度收尾为全阶段完成。"""
    completed_frame = json.dumps(
        {
            "__deepsearch_status__": "completed",
            "conversation_id": "C1",
            "final_result": {
                "response_content": "<html><body>研究报告</body></html>",
                "response_content_type": "text/html",
            },
        }
    )
    proc = _Proc([], running=True)
    proc.stdout = _RaceStopReader((completed_frame + "\n").encode("utf-8"))
    push = AsyncMock()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=_race_route()):
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_html",
                new=AsyncMock(return_value="/out/report.html"),
            )
        )
        stack.enter_context(
            patch.object(
                dt, "deepresearch_todo_path", side_effect=RuntimeError("no todo")
            )
        )
        task = asyncio.create_task(
            dt.deepresearch_stream._func(action="start", query="race")
        )
        await asyncio.sleep(0.01)  # 让消费者阻塞在首次 read
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    payloads = [call.args[0]["payload"] for call in push.send_push.await_args_list]
    file_payloads = [p for p in payloads if p.get("event_type") == "chat.file"]
    assert file_payloads
    assert file_payloads[0]["files"][0]["path"] == "/out/report.html"
    assert file_payloads[0]["files"][0]["mime_type"] == "text/html"
    task_updates = [p for p in payloads if p.get("event_type") == "task.update"]
    assert task_updates
    final_update = task_updates[-1]
    assert final_update["completed_tasks"] == 4
    assert final_update["in_progress_tasks"] == 0


@pytest.mark.asyncio
async def test_stop_without_race_keeps_stop_semantics():
    """修复A回归：无 completed 帧的纯停止路径行为不变——只优雅停止，
    不推送任何报告产物。"""
    proc = _Proc([], running=True)
    proc.stdout = _RaceStopReader(b"")
    push = AsyncMock()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=_race_route()):
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        task = asyncio.create_task(
            dt.deepresearch_stream._func(action="start", query="stop")
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    payloads = [call.args[0]["payload"] for call in push.send_push.await_args_list]
    assert not [p for p in payloads if p.get("event_type") == "chat.file"]


@pytest.mark.asyncio
async def test_completed_marker_requires_all_section_progress():
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": "report"},
                }
            )
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert outcome["error_code"] == "incomplete_section_progress"


@pytest.mark.asyncio
async def test_completed_marker_accepts_p_numbered_sections_beneath_wrapper_heading(
    tmp_path: Path,
):
    sdk_usage = {
        "input_tokens": 120,
        "output_tokens": 30,
        "total_tokens": 150,
        "llm_call_count": 2,
        "agent_name_token_usage": [],
    }
    outline = (
        "# 大纲：用户需求洞察报告\n"
        "## 页面规划\n"
        "### P1: 用户画像构建（重点）\n"
        "### P2: 行为习惯分析（重点）\n"
        "### P3: 真实痛点挖掘（重点）\n"
        "### P4: 消费决策逻辑剖析（重点）\n"
        "### P5: 潜在需求识别与产品设计建议（重点）"
    )
    lines = [
        json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
        json.dumps({"agent": "outline", "content": outline}),
        *[
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": str(index),
                    "section_total": 5,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            )
            for index in range(1, 6)
        ],
        json.dumps(
            {
                "__deepsearch_status__": "completed",
                "conversation_id": "C1",
                "final_result": {
                    "response_content": "# Final",
                    "workflow_llm_token_usage": sdk_usage,
                },
            }
        ),
    ]
    proc = _Proc(lines)
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock())
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
        "workflow_llm_token_usage": sdk_usage,
    }


@pytest.mark.asyncio
async def test_completed_marker_accepts_sdk_final_report_after_degraded_section(
    tmp_path: Path,
):
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 2,
                    "event": "done",
                }
            ),
            json.dumps(
                {
                    "agent": "source_tracer",
                    "section_idx": "0",
                    "event": "done",
                    "content": "validating citations",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {
                        "response_content": "# Final",
                        "warning_info": "one section degraded",
                    },
                }
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock())
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
    }


@pytest.mark.asyncio
async def test_completed_marker_accepts_formal_sdk_end_result_when_section_done_is_missing(
    tmp_path: Path,
):
    """The SDK's successful EndNode result is the authoritative workflow boundary."""
    final_result = {"response_content": "# Final"}
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 2,
                    "event": "done",
                }
            ),
            json.dumps(
                {
                    "agent": "reporter",
                    "section_idx": "0",
                    "event": "start",
                    "content": "assembling report",
                }
            ),
            json.dumps(
                {
                    "agent": "end",
                    "section_idx": "0",
                    "event": "summary_response",
                    "content": json.dumps(final_result),
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": final_result,
                }
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock())
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
    }


@pytest.mark.asyncio
async def test_completed_marker_delivers_large_sdk_end_result(tmp_path: Path):
    """Large final results are terminal artifacts, not process-display text."""
    final_result = {
        "response_content": "# Final",
        "content": "x" * MAX_CHUNK_TEXT_CHARS,
    }
    end_content = json.dumps(final_result)
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "end",
                    "section_idx": "0",
                    "event": "summary_response",
                    "content": end_content,
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": final_result,
                }
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)

    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock())
        )
        write_artifacts = stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert len(end_content) > MAX_CHUNK_TEXT_CHARS
    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
    }
    write_artifacts.assert_awaited_once()


@pytest.mark.asyncio
async def test_completed_marker_delivers_report_above_legacy_limits(tmp_path: Path):
    content = "x" * (16 * 1024 * 1024 + 1) + " REPORT_SECRET"
    final_result = {
        "response_content": content,
        "citations": [{"title": "source", "url": "https://example.org"}] * 6000,
    }
    proc = _Proc([
        json.dumps({"agent": "end", "section_idx": "0",
                    "event": "summary_response", "content": json.dumps(final_result)}),
        json.dumps({"__deepsearch_status__": "completed", "conversation_id": "C1",
                    "final_result": final_result}),
    ])
    route = {"request_id": "R1", "channel_id": "CH1", "session_id": "S1",
             "service_id": "default", "agent_id": "default"}
    push = AsyncMock()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=route):
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "_build_deepresearch_request_config",
                                        return_value=_valid_config(LLM_API_KEY="REPORT_SECRET")))
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        write = stack.enter_context(patch.object(
            dt, "_write_report_artifacts_stream",
            new=AsyncMock(return_value={"md": str(tmp_path / "report.md")}),
        ))
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["status"] == "completed"
    assert outcome["report_delivered"] is True
    delivered = write.await_args.args[0]
    assert delivered["response_content"].startswith(content[:100])
    assert "REPORT_SECRET" not in delivered["response_content"]
    assert len(delivered["citations"]) == 6000
    assert any(call.args[0]["payload"].get("event_type") == "chat.file"
               for call in push.send_push.await_args_list)


@pytest.mark.asyncio
async def test_completed_marker_rejects_sdk_end_result_with_exception() -> None:
    final_result = {
        "response_content": "# Partial",
        "exception_info": "report workflow failed",
    }
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "reporter",
                    "section_idx": "0",
                    "event": "start",
                    "content": "assembling report",
                }
            ),
            json.dumps(
                {
                    "agent": "end",
                    "section_idx": "0",
                    "event": "summary_response",
                    "content": json.dumps(final_result),
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": final_result,
                }
            ),
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome["error_code"] == "incomplete_section_progress"


@pytest.mark.asyncio
async def test_completed_marker_rejects_final_pipeline_that_only_started(tmp_path: Path):
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 2,
                    "event": "done",
                }
            ),
            json.dumps(
                {
                    "agent": "source_tracer",
                    "section_idx": "0",
                    "event": "start",
                    "content": "validating citations",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": "# Final"},
                }
            ),
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome["error_code"] == "incomplete_section_progress"


@pytest.mark.asyncio
async def test_completed_report_delivers_markdown_html_and_hidden_bundle(tmp_path: Path):
    final_result = {"response_content": "# Final", "infer_messages": [], "chart_messages": []}
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": final_result,
                    "raw_report_path": "/hidden/raw.md",
                    "citations_preview_path": "/hidden/citations.preview.json",
                    "citations_path": "/must/not/expose.json",
                }
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    write_report = AsyncMock(
        return_value=(
            {"md": str(tmp_path / "r.md"), "html": str(tmp_path / "r.html")},
            "fallback",
            "invoke_llm",
            "llm_call_failed",
        )
    )
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(
            patch.object(dt, "_write_report_artifacts_stream", new=write_report)
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q", file_name="r")
        )

    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
        "html_style_status": "fallback",
        "html_style_phase": "invoke_llm",
        "html_style_reason_code": "llm_call_failed",
    }
    file_payload = next(
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "chat.file"
    )
    assert [item["name"] for item in file_payload["files"]] == ["r.md", "r.html"]
    assert [item["mime_type"] for item in file_payload["files"]] == [
        "text/markdown",
        "text/html",
    ]
    assert file_payload["metadata"]["htmlStyleStatus"] == "fallback"
    assert file_payload["metadata"]["htmlStylePhase"] == "invoke_llm"
    assert file_payload["metadata"]["htmlStyleReasonCode"] == "llm_call_failed"
    serialized = json.dumps(file_payload)
    assert "/hidden/raw.md" in serialized
    assert "/hidden/citations.preview.json" in serialized
    assert "/must/not/expose.json" not in serialized


@pytest.mark.asyncio
async def test_completed_native_html_delivers_exactly_one_brief_file(tmp_path: Path):
    native_html = "<!doctype html><html><body>Brief</body></html>"
    final_result = {
        "response_content": native_html,
        "response_content_type": "text/html",
    }
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "brief_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "done",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": final_result,
                    "raw_report_path": "/must/not/expose.md",
                }
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    html_path = tmp_path / "brief-v1.html"
    write_html = AsyncMock(return_value=str(html_path))
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(patch.object(dt, "_write_report_html", new=write_html))
        markdown_writer = stack.enter_context(
            patch.object(dt, "_write_report_artifacts_stream", new=AsyncMock())
        )
        generic_html = stack.enter_context(
            patch.object(dt, "_generate_report_html", new=AsyncMock())
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="start",
                query="q",
                file_name="brief.md",
            )
        )

    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
    }
    write_html.assert_awaited_once_with(native_html, "brief.md")
    markdown_writer.assert_not_awaited()
    generic_html.assert_not_awaited()
    file_payload = next(
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "chat.file"
    )
    assert file_payload == {
        "event_type": "chat.file",
        "files": [
            {
                "path": str(html_path),
                "name": "brief-v1.html",
                "mime_type": "text/html",
            }
        ],
    }


@pytest.mark.asyncio
async def test_completed_unknown_response_mime_fails_without_report_file(tmp_path: Path):
    final_result = {
        "response_content": "opaque",
        "response_content_type": "application/octet-stream",
    }
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "brief_html_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "done",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": final_result,
                }
            ),
        ]
    )
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        markdown_writer = stack.enter_context(
            patch.object(dt, "_write_report_artifacts_stream", new=AsyncMock())
        )
        html_writer = stack.enter_context(
            patch.object(dt, "_write_report_html", new=AsyncMock())
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome["error_code"] == "stream_protocol_invalid"
    markdown_writer.assert_not_awaited()
    html_writer.assert_not_awaited()
    assert not any(
        call.args[0]["payload"].get("event_type") == "chat.file"
        for call in push.send_push.await_args_list
    )


async def _run_delayed_final_report_heartbeat_case(
    monkeypatch: pytest.MonkeyPatch,
    *,
    node_chunk: dict[str, Any],
    final_result: dict[str, Any],
    writer_name: str,
    writer_result: object,
) -> tuple[dict[str, Any], _DelayedFinalReportReader, list[tuple[str, int]]]:
    initial = b"".join(
        (
            json.dumps(
                {"__deepsearch_status__": "started", "conversation_id": "C1"}
            ).encode("utf-8")
            + b"\n",
            json.dumps(node_chunk).encode("utf-8") + b"\n",
        )
    )
    terminal = (
        json.dumps(
            {
                "__deepsearch_status__": "completed",
                "conversation_id": "C1",
                "final_result": final_result,
            }
        ).encode("utf-8")
        + b"\n"
    )
    reader = _DelayedFinalReportReader(
        initial,
        terminal,
        delay=0.08,
        initial_delay=0.06,
    )
    proc = _Proc()
    proc.stdout = reader
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    heartbeat_observations: list[tuple[str, int]] = []
    phase = "stream"

    async def record_push(envelope: dict[str, Any]) -> None:
        payload = envelope["payload"]
        if (
            payload.get("event_type") == "chat.processing_status"
            and payload.get("current_task") == "in_progress"
        ):
            heartbeat_observations.append((phase, reader.reads))

    push.send_push.side_effect = record_push

    async def delayed_write(*_args: Any, **_kwargs: Any) -> object:
        nonlocal phase
        phase = "artifact"
        await asyncio.sleep(0.08)
        return writer_result

    monkeypatch.setattr(
        dt,
        "DEEPRESEARCH_FINAL_REPORT_PROGRESS_INTERVAL_SECONDS",
        0.02,
        raising=False,
    )
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(
                dt,
                writer_name,
                new=delayed_write,
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    return outcome, reader, heartbeat_observations


@pytest.mark.asyncio
async def test_final_report_idle_stream_emits_processing_heartbeat_without_cancelling_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    outcome, reader, heartbeat_observations = (
        await _run_delayed_final_report_heartbeat_case(
            monkeypatch,
            node_chunk={
                "agent": "sub_reporter",
                "section_idx": "1",
                "section_total": 1,
                "event": "summary_response",
                "content": "SUCCESS",
            },
            final_result={"response_content": "# Final"},
            writer_name="_write_report_artifacts_stream",
            writer_result={"md": str(tmp_path / "r.md")},
        )
    )

    assert len(heartbeat_observations) >= 4
    stream_heartbeat_reads = {
        read_number
        for observed_phase, read_number in heartbeat_observations
        if observed_phase == "stream"
    }
    assert stream_heartbeat_reads == {2}
    assert any(
        observed_phase == "artifact"
        for observed_phase, _read_number in heartbeat_observations
    )
    assert reader.cancelled is False
    assert outcome["status"] == "completed"
    assert outcome["report_delivered"] is True


@pytest.mark.asyncio
async def test_processing_status_sent_during_stage_1_3_silence(
    monkeypatch: pytest.MonkeyPatch,
):
    """SDK silence before final-report stage must still emit processing heartbeats."""
    initial = (
        json.dumps(
            {"__deepsearch_status__": "started", "conversation_id": "C1"}
        ).encode("utf-8")
        + b"\n"
    )
    terminal = (
        json.dumps(
            {
                "__deepsearch_status__": "error",
                "conversation_id": "C1",
                "error_code": "workflow_boom",
                "error": "boom",
            }
        ).encode("utf-8")
        + b"\n"
    )
    reader = _DelayedFinalReportReader(initial, terminal, delay=0.08)
    proc = _Proc()
    proc.stdout = reader
    route = {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    heartbeat_observations: list[int] = []

    async def record_push(envelope: dict[str, Any]) -> None:
        payload = envelope["payload"]
        if (
            payload.get("event_type") == "chat.processing_status"
            and payload.get("current_task") == "in_progress"
        ):
            heartbeat_observations.append(reader.reads)

    push.send_push.side_effect = record_push

    monkeypatch.setattr(
        dt,
        "DEEPRESEARCH_FINAL_REPORT_PROGRESS_INTERVAL_SECONDS",
        0.02,
        raising=False,
    )
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert len(heartbeat_observations) >= 1
    assert outcome["status"] == "error"


@pytest.mark.asyncio
async def test_brief_final_report_idle_stream_emits_processing_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    native_html = "<!doctype html><html><body>Brief</body></html>"
    outcome, reader, heartbeat_observations = (
        await _run_delayed_final_report_heartbeat_case(
            monkeypatch,
            node_chunk={
                "agent": "brief_reporter",
                "section_idx": "0",
                "event": "done",
            },
            final_result={
                "response_content": native_html,
                "response_content_type": "text/html",
            },
            writer_name="_write_report_html",
            writer_result=str(tmp_path / "brief-v1.html"),
        )
    )

    assert any(
        observed_phase == "stream" and read_number == 2
        for observed_phase, read_number in heartbeat_observations
    )
    assert any(
        observed_phase == "artifact"
        for observed_phase, _read_number in heartbeat_observations
    )
    assert reader.cancelled is False
    assert outcome["status"] == "completed"
    assert outcome["report_delivered"] is True


@pytest.mark.asyncio
async def test_brief_sub_reporter_completion_keeps_silent_final_pipeline_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    native_html = "<!doctype html><html><body>Brief</body></html>"
    outcome, reader, heartbeat_observations = (
        await _run_delayed_final_report_heartbeat_case(
            monkeypatch,
            node_chunk={
                "agent": "brief_sub_reporter",
                "section_idx": "0",
                "event": "done",
                "content": "章节写作完成",
            },
            final_result={
                "response_content": native_html,
                "response_content_type": "text/html",
            },
            writer_name="_write_report_html",
            writer_result=str(tmp_path / "brief-v1.html"),
        )
    )

    assert any(
        observed_phase == "stream" and read_number == 2
        for observed_phase, read_number in heartbeat_observations
    )
    assert reader.cancelled is False
    assert outcome["status"] == "completed"
    assert outcome["report_delivered"] is True


def test_offline_html_converter_sanitizes_active_content(tmp_path: Path):
    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.convert_html_offline import (
        convert_md_to_html,
    )

    source = tmp_path / "report.md"
    target = tmp_path / "report.html"
    source.write_text(
        '# Report\n\n<script>alert(1)</script>\n\n<a href="javascript:alert(2)" onclick="x()">bad</a>',
        encoding="utf-8",
    )
    convert_md_to_html(source, target)
    rendered = target.read_text(encoding="utf-8").lower()
    assert "<script>alert(1)</script>" not in rendered
    assert "javascript:alert(2)" not in rendered
    assert "onclick=" not in rendered


@pytest.mark.parametrize(
    "attack",
    [
        '<a href="&#x6a;avascript:alert(1)">entity</a>',
        '<a href="java&#10;script:alert(2)">control</a>',
        '<svg><a xlink:href="javascript:alert(3)">svg-secret</a></svg>',
        '<math><mtext href="javascript:alert(4)">math-secret</mtext></math>',
        '<iframe srcdoc="<script>alert(5)</script>">frame-secret</iframe>',
        '<img src="https://safe.invalid/x" style="x" onerror="alert(6)" '
        'srcdoc="bad"><script><b>malformed-secret',
    ],
)
def test_offline_html_allowlist_blocks_parser_bypass_payloads(
    tmp_path: Path, attack: str
):
    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.convert_html_offline import (
        convert_md_to_html,
    )

    source = tmp_path / "report.md"
    target = tmp_path / "report.html"
    source.write_text(f"# Report\n\n{attack}\n", encoding="utf-8")
    convert_md_to_html(source, target)
    body = target.read_text(encoding="utf-8").split("<body>", 1)[1]
    lowered = body.lower()
    for forbidden in (
        "javascript:",
        "xlink:",
        "srcdoc=",
        "style=",
        "onerror=",
        "<svg",
        "<math",
        "<iframe",
        "alert(",
        "svg-secret",
        "math-secret",
        "frame-secret",
        "malformed-secret",
    ):
        assert forbidden not in lowered


def test_offline_html_allowlist_preserves_normal_markdown_structures(
    tmp_path: Path,
):
    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.convert_html_offline import (
        convert_md_to_html,
    )

    source = tmp_path / "report.md"
    target = tmp_path / "report.html"
    source.write_text(
        "# Report\n\n[link](https://example.invalid/path)\n\n"
        "![alt](/images/chart.png)\n\n| A | B |\n|---|---|\n| 1 | 2 |\n",
        encoding="utf-8",
    )
    convert_md_to_html(source, target)
    body = target.read_text(encoding="utf-8").split("<body>", 1)[1]
    assert '<a href="https://example.invalid/path"' in body
    assert '<img alt="alt" src="/images/chart.png">' in body
    assert "<table>" in body and "<th>A</th>" in body and "<td>1</td>" in body


def test_offline_html_converter_rejects_symlink_input(tmp_path: Path):
    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.convert_html_offline import (
        convert_md_to_html,
    )

    real = tmp_path / "real.md"
    real.write_text("secret", encoding="utf-8")
    source = tmp_path / "report.md"
    try:
        source.symlink_to(real)
    except OSError:
        # Creating symlinks needs privilege on Windows; the rejection
        # semantics are covered where symlinks are creatable.
        pytest.skip("symlink creation requires privilege on this platform")
    with pytest.raises(OSError, match="unsafe Markdown input"):
        convert_md_to_html(source, tmp_path / "report.html")


def test_offline_html_converter_never_overwrites_existing_or_symlink_output(
    tmp_path: Path,
):
    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.convert_html_offline import (
        convert_md_to_html,
    )

    source = tmp_path / "report.md"
    source.write_text("# report", encoding="utf-8")
    protected = tmp_path / "protected.html"
    protected.write_text("keep", encoding="utf-8")
    output = tmp_path / "report.html"
    try:
        output.symlink_to(protected)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")
    with pytest.raises(FileExistsError):
        convert_md_to_html(source, output)
    assert protected.read_text(encoding="utf-8") == "keep"


def test_offline_converter_has_no_sdk_import():
    import inspect

    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin import (
        convert_html_offline,
    )

    assert "openjiuwen_deepsearch" not in inspect.getsource(convert_html_offline)


def test_styled_zip_member_count_and_size_are_bounded(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(dt, "DEEPRESEARCH_ZIP_MAX_MEMBERS", 1)
    payload = _zip_payload(
        [
            ("report_bundle/report.html", b"ok", None),
            ("report_bundle/a.txt", b"a", None),
        ]
    )
    with pytest.raises(ValueError, match="member limit"):
        dt._extract_styled_bundle(payload, tmp_path / "count")

    monkeypatch.setattr(dt, "DEEPRESEARCH_ZIP_MAX_MEMBERS", 10)
    monkeypatch.setattr(dt, "DEEPRESEARCH_ZIP_MEMBER_MAX_BYTES", 1)
    with pytest.raises(ValueError, match="member limit"):
        dt._extract_styled_bundle(
            _zip_payload([("report_bundle/report.html", b"too large", None)]),
            tmp_path / "size",
        )


@pytest.mark.asyncio
async def test_report_publication_writes_markdown_html_snapshot_and_provenance(
    tmp_path: Path,
):
    final_result = {
        "response_content": "# Report\n\nClaim [1].",
        "citations": [{"id": 1, "url": "https://example.invalid/source"}],
        "infer_messages": [],
        "chart_messages": [],
    }
    citation_artifacts = {
        "raw_report_path": "/hidden/raw.md",
        "citations_preview_path": "/hidden/citations.preview.json",
    }
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)):
        (
            artifacts,
            html_style_status,
            html_style_phase,
            html_style_reason_code,
        ) = await dt._write_report_artifacts_stream(
            final_result, "Research", "C1", citation_artifacts
        )

    assert set(artifacts) == {"md", "html"}
    assert html_style_status == "fallback"
    assert html_style_phase is None
    assert html_style_reason_code is None
    markdown = Path(artifacts["md"])
    assert markdown.read_text(encoding="utf-8").startswith("# Report")
    assert Path(artifacts["html"]).read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
    provenance = json.loads(markdown.with_suffix(".provenance.json").read_text())
    snapshot = json.loads(markdown.with_suffix(".final-result.json").read_text())
    assert provenance["conversation_id"] == "C1"
    assert provenance["citation_artifacts"] == citation_artifacts
    assert provenance["content_sha256"]
    assert snapshot["response_content"] == final_result["response_content"]


@pytest.mark.asyncio
async def test_native_html_publication_is_exclusive_and_creates_no_markdown_sidecars(
    tmp_path: Path,
):
    native_html = "<!doctype html><html><body>native</body></html>"
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)):
        first, second = await asyncio.gather(
            dt._write_report_html(native_html, "Research.md"),
            dt._write_report_html(native_html, "Research.html"),
        )

    assert {Path(first).name, Path(second).name} == {
        "Research-v1.html",
        "Research-2-v1.html",
    }
    assert Path(first).read_text(encoding="utf-8") == native_html
    assert Path(second).read_text(encoding="utf-8") == native_html
    assert list(tmp_path.glob("*.md")) == []
    assert list(tmp_path.glob("*.json")) == []
    assert dt._REPORT_OUTPUT_LOCKS == {}


@pytest.mark.asyncio
async def test_html_failure_keeps_published_markdown(tmp_path: Path):
    final_result = {
        "response_content": "# Report",
        "infer_messages": [],
        "chart_messages": [],
    }
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)), patch.object(
        dt, "_generate_report_html", new=AsyncMock(return_value=None)
    ):
        (
            artifacts,
            html_style_status,
            html_style_phase,
            html_style_reason_code,
        ) = await dt._write_report_artifacts_stream(
            final_result, "Research", "C1"
        )

    assert set(artifacts) == {"md"}
    assert html_style_status is None
    assert html_style_phase is None
    assert html_style_reason_code is None
    assert Path(artifacts["md"]).is_file()


@pytest.mark.asyncio
async def test_html_exception_still_publishes_markdown(tmp_path: Path):
    final_result = {
        "response_content": "# Report",
        "infer_messages": [],
        "chart_messages": [],
    }
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)), patch.object(
        dt,
        "_generate_report_html",
        new=AsyncMock(side_effect=ValueError("html render failed")),
    ):
        (
            artifacts,
            html_style_status,
            html_style_phase,
            html_style_reason_code,
        ) = await dt._write_report_artifacts_stream(
            final_result, "Research", "C1"
        )

    assert set(artifacts) == {"md"}
    assert html_style_status is None
    assert html_style_phase is None
    assert html_style_reason_code is None
    assert Path(artifacts["md"]).is_file()


def test_error_detail_keeps_only_path_basename():
    assert dt._basename_paths(
        r"failed to write D:\zzm\relay-claw\workspace\report.md"
    ) == "failed to write report.md"
    assert dt._basename_paths(
        "failed to write /home/user/workspace/report.md"
    ) == "failed to write report.md"
    assert dt._basename_paths(
        r"failed to write C:\Users\A B\report.md"
    ) == "failed to write report.md"


@pytest.mark.asyncio
async def test_progress_file_is_precreated_in_private_owned_directory():
    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error": "done"})])
    observations: list[tuple[Path, os.stat_result, os.stat_result]] = []

    async def inspect_spawn(*args, **kwargs):
        del kwargs
        progress = Path(args[args.index("--progress-file") + 1])
        observations.append((progress, progress.parent.lstat(), progress.lstat()))
        return proc

    import stat

    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config()), patch.object(
        dt, "_build_deepresearch_child_env", return_value={"PATH": "/runtime/bin"}
    ), patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=inspect_spawn)):
        await dt.deepresearch_stream._func(action="start", query="q")

    assert len(observations) == 1
    progress, parent, leaf = observations[0]
    assert progress.parent.parent == Path(__import__("tempfile").gettempdir())
    assert stat.S_ISDIR(parent.st_mode)
    assert stat.S_ISREG(leaf.st_mode)
    assert leaf.st_nlink == 1
    if os.name != "nt":
        # POSIX mode bits are not materialized on Windows.
        assert stat.S_IMODE(parent.st_mode) == 0o700
        assert stat.S_IMODE(leaf.st_mode) == 0o600


@pytest.mark.asyncio
async def test_concurrent_same_title_report_publication_allocates_distinct_outputs(
    tmp_path: Path,
):
    final_result = {
        "response_content": "# Report",
        "infer_messages": [],
        "chart_messages": [],
    }
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)):
        first_result, second_result = await asyncio.gather(
            dt._write_report_artifacts_stream(final_result, "Same", "C1"),
            dt._write_report_artifacts_stream(final_result, "Same", "C2"),
        )

    first, _, _, _ = first_result
    second, _, _, _ = second_result
    assert first["md"] != second["md"]
    assert Path(first["md"]).is_file()
    assert Path(second["md"]).is_file()
    assert dt._REPORT_OUTPUT_LOCKS == {}


def test_report_publication_fails_closed_when_output_root_is_swapped(
    tmp_path: Path,
):
    from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin import report_bundle

    workspace = tmp_path / "workspace"
    moved = tmp_path / "moved-workspace"
    attacker = tmp_path / "attacker"
    original = report_bundle.build_report_bundle

    def build_then_swap(*args, **kwargs):
        bundle = original(*args, **kwargs)
        workspace.rename(moved)
        attacker.mkdir()
        try:
            workspace.symlink_to(attacker, target_is_directory=True)
        except OSError:
            pytest.skip(
                "symlink creation requires privilege on this platform"
            )
        return bundle

    final_result = {
        "response_content": "# Report",
        "infer_messages": [],
        "chart_messages": [],
    }
    with patch.object(dt, "get_cwd", return_value=str(workspace)), patch.object(
        report_bundle, "build_report_bundle", side_effect=build_then_swap
    ):
        with pytest.raises(OSError, match="output root"):
            dt._write_report_markdown(final_result, "Report", "C1")

    assert list(attacker.iterdir()) == []


def test_route_output_root_symlink_is_rejected_without_outside_write(
    tmp_path: Path,
):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        workspace.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")
    route_token = dt.push_deepresearch_route(
        "request",
        "channel",
        "session",
        output_dir=str(workspace),
    )
    final_result = {
        "response_content": "# Report",
        "infer_messages": [],
        "chart_messages": [],
    }
    try:
        with pytest.raises(OSError, match="output root"):
            dt._write_report_markdown(final_result, "Report", "C1")
    finally:
        dt.reset_deepresearch_route(route_token)

    assert list(outside.iterdir()) == []


def test_windows_output_root_reparse_point_is_rejected(tmp_path: Path):
    metadata = SimpleNamespace(
        st_mode=stat.S_IFDIR | 0o700,
        st_dev=1,
        st_ino=2,
        st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
    )
    with patch.object(dt, "_uses_windows_path_publication", return_value=True), patch.object(
        Path, "lstat", return_value=metadata
    ):
        with pytest.raises(OSError, match="output root"):
            dt._open_output_root(tmp_path)


def test_progress_artifact_accepts_windows_synthetic_mode_bits(
    tmp_path: Path, monkeypatch
):
    directory = tmp_path / "deepresearch-progress"
    directory.mkdir(mode=0o700)
    original_lstat = Path.lstat
    original_fstat = os.fstat

    def windows_lstat(path: Path):
        metadata = original_lstat(path)
        if path == directory:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o777,
                st_dev=metadata.st_dev,
                st_ino=metadata.st_ino,
                st_file_attributes=0,
            )
        return metadata

    def windows_fstat(descriptor: int):
        metadata = original_fstat(descriptor)
        return SimpleNamespace(
            st_mode=stat.S_IFREG | 0o666,
            st_dev=metadata.st_dev,
            st_ino=metadata.st_ino,
            st_nlink=1,
            st_file_attributes=0,
        )

    monkeypatch.setattr(dt.tempfile, "mkdtemp", lambda **_kwargs: str(directory))
    monkeypatch.setattr(Path, "lstat", windows_lstat)
    monkeypatch.setattr(dt.os, "fstat", windows_fstat)

    artifact = dt._create_progress_artifact()
    try:
        assert artifact.path == directory / "progress.jsonl"
    finally:
        dt._remove_progress_artifact(artifact)


def test_build_deepresearch_config_maps_only_required_values(monkeypatch):
    monkeypatch.delenv("SEARCH_SERVICE_ALLOW_UNSAFE_URL", raising=False)
    source = {
        "MODEL_NAME": "model",
        "MODEL_PROVIDER": "OpenRouter",
        "API_BASE": "https://llm.invalid/v1",
        "API_KEY": "llm-key",
        "BOCHA_API_KEY": "search-key",
        "UNRELATED_SECRET": "must-not-copy",
        "TOOL_SSL_VERIFY": "true",
    }
    config = dt._build_deepresearch_config(source)
    assert config["LLM_MODEL_NAME"] == "model"
    assert config["LLM_MODEL_TYPE"] == "openai"
    assert config["LLM_BASE_URL"] == "https://llm.invalid/v1"
    assert config["LLM_API_KEY"] == "llm-key"
    assert config["WEB_SEARCH_ENGINE_NAME"] == "bocha"
    assert config["WEB_SEARCH_API_KEY"] == "search-key"
    assert config["TOOL_SSL_VERIFY"] == "true"
    # SSRF 旁路开关：默认值为 "true"
    assert config["SEARCH_SERVICE_ALLOW_UNSAFE_URL"] == "true"
    assert "UNRELATED_SECRET" not in config


def test_build_deepresearch_config_ssrf_bypass_can_be_disabled_via_env(monkeypatch):
    """验证 SEARCH_SERVICE_ALLOW_UNSAFE_URL 可通过环境变量关闭"""
    monkeypatch.setenv("SEARCH_SERVICE_ALLOW_UNSAFE_URL", "false")
    source = {
        "MODEL_NAME": "model",
        "API_BASE": "https://llm.invalid/v1",
        "API_KEY": "llm-key",
        "BOCHA_API_KEY": "search-key",
    }
    config = dt._build_deepresearch_config(source)
    assert config["SEARCH_SERVICE_ALLOW_UNSAFE_URL"] == "false"


def test_build_deepresearch_config_ssrf_bypass_prefers_source(monkeypatch):
    """验证 SEARCH_SERVICE_ALLOW_UNSAFE_URL 优先从 source 读取，而非环境变量"""
    monkeypatch.setenv("SEARCH_SERVICE_ALLOW_UNSAFE_URL", "false")
    source = {
        "MODEL_NAME": "model",
        "API_BASE": "https://llm.invalid/v1",
        "API_KEY": "llm-key",
        "BOCHA_API_KEY": "search-key",
        "SEARCH_SERVICE_ALLOW_UNSAFE_URL": "true",
    }
    config = dt._build_deepresearch_config(source)
    assert config["SEARCH_SERVICE_ALLOW_UNSAFE_URL"] == "true"


@pytest.mark.parametrize(
    "source",
    [
        {"WEB_SEARCH_ENGINE_NAME": "petal", "WEB_SEARCH_API_KEY": "key"},
        {"WEB_SEARCH_ENGINE_NAME": "petal", "WEB_SEARCH_URL": "https://search"},
        {"WEB_SEARCH_ENGINE_NAME": "bocha"},
    ],
)
def test_build_deepresearch_config_rejects_partial_search_by_omission(source):
    config = dt._build_deepresearch_config(source)
    assert dt._validate_deepresearch_search_config(config) is not None


def test_build_deepresearch_config_empty_values_are_not_forwarded():
    config = dt._build_deepresearch_config(
        {"LLM_API_KEY": "", "BOCHA_API_KEY": "search-key"}
    )
    assert "LLM_API_KEY" not in config
    assert all(value != "" for value in config.values())


def test_styled_export_auth_carries_only_maas_authorization():
    authorization = "Basic c3R5bGUtcmVxdWVzdA=="
    auth = dt._build_styled_export_llm_auth(
        {
            "default_headers": json.dumps(
                {"authorization": authorization, "X-Unrelated": "must-not-cross"}
            )
        },
        {"general": {"api_key": "huawei-maas-session"}},
    )

    assert json.loads(auth["default_headers"]) == {
        "Authorization": authorization
    }
    assert "X-Unrelated" not in auth["default_headers"]


def test_styled_export_auth_does_not_apply_to_ordinary_api_keys():
    assert dt._build_styled_export_llm_auth(
        {"default_headers": "not-json"},
        {"general": {"api_key": "ordinary-api-key"}},
    ) == {}


@pytest.mark.parametrize(
    "raw_headers",
    [
        "",
        "{}",
        '{"X-Other":"1"}',
        '{"Authorization":"Basic one","authorization":"Basic two"}',
    ],
)
def test_styled_export_auth_fails_closed_without_one_maas_authorization(
    raw_headers: str,
):
    with pytest.raises(ValueError, match="MaaS Authorization is unavailable"):
        dt._build_styled_export_llm_auth(
            {"default_headers": raw_headers},
            {"general": {"api_key": "huawei-maas-session"}},
        )


def test_resolve_runner_rejects_symlink_and_hardlink(tmp_path: Path):
    shared = tmp_path / "shared"
    scripts = shared / "deepresearch" / "scripts"
    scripts.mkdir(parents=True)
    real = tmp_path / "real-runner.py"
    real.write_text("# runner", encoding="utf-8")
    runner = scripts / "run_deepsearch.py"
    try:
        runner.symlink_to(real)
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")
    with patch.object(dt, "get_shared_agent_skills_dirs", return_value=[shared]):
        assert dt._resolve_run_script() == ""
    runner.unlink()
    os.link(real, runner)
    with patch.object(dt, "get_shared_agent_skills_dirs", return_value=[shared]):
        assert dt._resolve_run_script() == ""


@pytest.mark.asyncio
async def test_missing_runner_and_search_config_do_not_spawn():
    spawn = AsyncMock()
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value=""
    ), patch("asyncio.create_subprocess_exec", new=spawn):
        missing_runner = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert missing_runner["error_code"] == "runner_missing"
    spawn.assert_not_awaited()

    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch.object(
        dt,
        "_build_deepresearch_request_config",
        return_value={"LLM_SSL_VERIFY": "false", "TOOL_SSL_VERIFY": "false"},
    ), patch.object(dt, "_build_deepresearch_child_env", return_value={}), patch(
        "asyncio.create_subprocess_exec", new=spawn
    ):
        missing_search = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert missing_search["error_code"] == "search_config_missing"
    spawn.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_feedback_questions_are_not_replaced():
    proc = _Proc(
        [
            json.dumps(
                {
                    "agent": "question_generator",
                    "message_type": "message_chunk",
                    "message_id": "Q1",
                    "content": "cached",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                    "questions": ["native"],
                }
            ),
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["marker"]["questions"] == ["native"]


@pytest.mark.asyncio
async def test_user_feedback_interrupt_injects_accumulated_report():
    proc = _Proc(
        [
            json.dumps({"agent": "reporter", "event": "start", "content": "report body"}),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "user_feedback_processor",
                    "conversation_id": "C1",
                }
            ),
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["marker"]["report"] == "report body"


@pytest.mark.asyncio
async def test_file_delivery_failure_never_falls_back_to_report_chat(tmp_path: Path):
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": "secret final report"},
                }
            ),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()

    async def fail_file(message):
        if message["payload"].get("event_type") == "chat.file":
            raise RuntimeError("delivery failed")

    push.send_push.side_effect = fail_file
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["error_code"] == "report_file_delivery_failed"
    assert "secret final report" not in json.dumps(
        [call.args[0] for call in push.send_push.await_args_list]
    )


@pytest.mark.asyncio
async def test_stage_three_remains_in_progress_when_research_fails():
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "collector_info_retrieval",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "start",
                    "content": "searching",
                }
            ),
            json.dumps({"__deepsearch_status__": "error", "error": "failed"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["status"] == "error"
    updates = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "task.update"
    ]
    assert updates
    assert any(
        task["task_id"] == "deepresearch_stage_3" and task["status"] == "in_progress"
        for task in updates[-1]["tasks"]
    )


@pytest.mark.asyncio
async def test_brief_process_content_reaches_gateway_as_text():
    detail = "证据详情：Redis 适合共享状态，SQLite 适合本地持久化。"
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "brief_info_collector",
                    "event": "message",
                    "reasoning_content": "正在判断证据覆盖范围",
                    "content": detail,
                },
                ensure_ascii=False,
            ),
            json.dumps({"__deepsearch_status__": "error", "error": "failed"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )

    assert outcome["status"] == "error"
    reasoning_payloads = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "chat.reasoning"
    ]
    assert any(
        payload.get("task_id") == "deepresearch_stage_3"
        and payload.get("stream_source_id") == "dr_brief_info_collector"
        and payload.get("content") == detail + "\n\n"
        for payload in reasoning_payloads
    )


@pytest.mark.asyncio
async def test_large_completed_marker_above_streamreader_limit_is_supported(tmp_path: Path):
    report = "R" * (70 * 1024)
    proc = _Proc(
        [
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": report},
                }
            ),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock())
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["status"] == "completed"


@pytest.mark.asyncio
async def test_no_terminal_marker_returns_bounded_stderr_tail():
    proc = _Proc([], stderr=b"diagnostic tail")
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["error_code"] == "terminal_marker_missing"
    assert outcome["stderr_tail"] == "diagnostic tail"


@pytest.mark.asyncio
async def test_long_child_stderr_preserves_the_final_exception():
    stderr = ("startup noise\n" * 3_000) + "Traceback: final root cause"
    proc = _Proc([], stderr=stderr.encode())
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert outcome["error_code"] == "terminal_marker_missing"
    assert len(outcome["stderr_tail"]) <= dt.DEEPRESEARCH_STDERR_OUTCOME_MAX_CHARS
    assert outcome["stderr_tail"].endswith("Traceback: final root cause")


@pytest.mark.asyncio
async def test_resume_positional_argument_order_is_preserved():
    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error": "done"})])
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        await dt.deepresearch_stream._func(
            "resume", "ignored", "C1", "feedback", "feedback_handler", "report", ""
        )
    assert b"feedback" not in proc.stdin.data


def _styled_bundle(root: Path) -> Path:
    bundle = root / "report_bundle"
    (bundle / "infer").mkdir(parents=True)
    (bundle / "charts").mkdir()
    (bundle / "report.html").write_text(
        '<a href="infer/a.html">infer</a><img src="charts/c.png">',
        encoding="utf-8",
    )
    (bundle / "infer" / "a.html").write_text("infer", encoding="utf-8")
    (bundle / "charts" / "c.png").write_bytes(b"png")
    return bundle


def test_install_styled_bundle_uses_dedicated_asset_directories(tmp_path: Path):
    bundle = _styled_bundle(tmp_path / "staging")
    html = tmp_path / "output" / "report.html"
    html.parent.mkdir()
    dt._install_styled_bundle(bundle, html)
    rendered = html.read_text(encoding="utf-8")
    assert 'href="report_html_infer/a.html"' in rendered
    assert 'src="report_html_charts/c.png"' in rendered
    assert (html.parent / "report_html_infer" / "a.html").is_file()
    assert (html.parent / "report_html_charts" / "c.png").is_file()


@pytest.mark.parametrize("target_kind", ["directory", "symlink"])
def test_install_styled_bundle_preserves_occupied_asset_target(
    tmp_path: Path, target_kind: str
):
    bundle = _styled_bundle(tmp_path / "staging")
    output = tmp_path / "output"
    output.mkdir()
    occupied = output / "report_html_infer"
    protected = tmp_path / "protected"
    if target_kind == "directory":
        occupied.mkdir()
        (occupied / "keep").write_text("keep", encoding="utf-8")
    else:
        protected.mkdir()
        (protected / "keep").write_text("keep", encoding="utf-8")
        try:
            occupied.symlink_to(protected, target_is_directory=True)
        except OSError:
            pytest.skip(
                "symlink creation requires privilege on this platform"
            )
    with pytest.raises((FileExistsError, OSError)):
        dt._install_styled_bundle(bundle, output / "report.html")
    assert not (output / "report.html").exists()
    if target_kind == "directory":
        assert (occupied / "keep").read_text() == "keep"
    else:
        assert (protected / "keep").read_text() == "keep"


def test_install_styled_bundle_rolls_back_owned_assets_after_html_collision(
    tmp_path: Path,
):
    bundle = _styled_bundle(tmp_path / "staging")
    output = tmp_path / "output"
    output.mkdir()
    html = output / "report.html"
    html.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        dt._install_styled_bundle(bundle, html)
    assert html.read_text(encoding="utf-8") == "keep"
    assert not (output / "report_html_infer").exists()
    assert not (output / "report_html_charts").exists()


def test_install_styled_bundle_rejects_symlink_source_member(tmp_path: Path):
    bundle = _styled_bundle(tmp_path / "staging")
    (bundle / "infer" / "a.html").unlink()
    try:
        (bundle / "infer" / "a.html").symlink_to(bundle / "report.html")
    except OSError:
        pytest.skip("symlink creation requires privilege on this platform")
    output = tmp_path / "output"
    output.mkdir()
    with pytest.raises(OSError, match="unsafe report asset"):
        dt._install_styled_bundle(bundle, output / "report.html")
    assert list(output.iterdir()) == []


class _NaturalExitReader(_Reader):
    def __init__(self, proc: "_NaturalExitProc", payload: bytes):
        super().__init__(payload)
        self.proc = proc

    async def read(self, size: int = -1) -> bytes:
        chunk = await super().read(size)
        if not chunk:
            self.proc.returncode = 0
        return chunk


class _NaturalExitProc(_Proc):
    def __init__(self, lines: list[str]):
        super().__init__([], running=True)
        payload = b"".join(line.encode() + b"\n" for line in lines)
        self.stdout = _NaturalExitReader(self, payload)


@pytest.mark.asyncio
async def test_interrupted_marker_waits_for_natural_runner_exit():
    proc = _NaturalExitProc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                }
            )
        ]
    )
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["status"] == "interrupted"
    assert proc.terminated == 0
    assert proc.waited >= 1


class _IgnoreTerminateProc(_Proc):
    def __init__(self):
        super().__init__([], running=True)

    async def wait(self) -> int:
        self.waited += 1
        if not self.killed:
            await asyncio.Event().wait()
        self.returncode = -9
        return self.returncode


@pytest.mark.asyncio
async def test_stop_process_kills_and_reaps_child_ignoring_terminate():
    proc = _IgnoreTerminateProc()
    await dt._stop_deepresearch_process(proc, timeout=0.01)
    assert proc.terminated == 1
    assert proc.killed == 1
    assert proc.waited == 2
    assert proc.returncode == -9


@pytest.mark.asyncio
async def test_feedback_resume_does_not_repeat_stage_one_transition():
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps({"__deepsearch_status__": "error", "error": "stop"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        await dt.deepresearch_stream._func(
            action="resume", conversation_id="C1", node="feedback_handler"
        )
    stage_one_updates = [
        call
        for call in push.send_push.await_args_list
        if any(
            task.get("task_id") == "deepresearch_stage_1"
            and task.get("status") == "in_progress"
            for task in call.args[0]["payload"].get("tasks", [])
        )
    ]
    assert stage_one_updates == []


@pytest.mark.asyncio
async def test_outline_resume_starts_from_stage_three_without_replaying_prior_stages():
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "collector_info_retrieval",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "start",
                    "content": "searching",
                }
            ),
            json.dumps({"__deepsearch_status__": "error", "error": "stop"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        await dt.deepresearch_stream._func(
            action="resume",
            conversation_id="C1",
            node="outline_interaction",
            interaction_result=(
                '{"status":"answered","answers":[{"question":"q",'
                '"selected_options":["outline_confirm"],"custom_input":null}]}'
            ),
        )

    payloads = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
    ]
    assert not any(
        payload.get("event_type") == "chat.delta"
        and "[DeepResearch 阶段" in payload.get("content", "")
        for payload in payloads
    )
    assert any(
        any(
            task.get("task_id") == "deepresearch_stage_3"
            and task.get("status") == "in_progress"
            for task in payload.get("tasks", [])
        )
        for payload in payloads
        if payload.get("event_type") == "task.update"
    )


@pytest.mark.asyncio
async def test_user_feedback_resume_can_complete_final_report_without_section_replay(
    tmp_path: Path,
):
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": "final"},
                }
            ),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="resume",
                conversation_id="C1",
                node="user_feedback_processor",
            )
        )
    assert outcome["status"] == "completed"
    payloads = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
    ]
    assert not any(
        payload.get("event_type") == "chat.delta"
        and "[DeepResearch 阶段" in payload.get("content", "")
        for payload in payloads
    )
    assert any(
        any(
            task.get("task_id") == "deepresearch_stage_4"
            and task.get("status") == "in_progress"
            for task in payload.get("tasks", [])
        )
        for payload in payloads
        if payload.get("event_type") == "task.update"
    )


def test_stage_for_resume_node_maps_stop_node_to_stage():
    """停止续跑:被停止节点 → 前端进度起始阶段;未映射节点回退 3。"""
    from jiuwenswarm.agents.harness.common.tools.deepresearch.stream_router import (
        stage_for_resume_node,
    )

    assert stage_for_resume_node("feedback_handler") == 1
    assert stage_for_resume_node("outline_interaction") == 2
    assert stage_for_resume_node("editor_team") == 3
    assert stage_for_resume_node("brief_info_collector") == 3
    # 最终报告节点:直播流中章节完成后流出 chunk 即开启 stage 4,
    # 停止在这些节点 → 续跑从 stage 4 恢复(与用户停止前看到的一致)
    assert stage_for_resume_node("brief_source_tracer") == 4
    assert stage_for_resume_node("brief_html_reporter") == 4
    assert stage_for_resume_node("reporter") == 4
    assert stage_for_resume_node("source_tracer") == 4
    # 非业务节点(start/end/agent_team 等)与空串回退研究阶段
    assert stage_for_resume_node("start") == 3
    assert stage_for_resume_node("") == 3


@pytest.mark.asyncio
async def test_stopped_main_agent_resume_publishes_parent_title_before_node_frames(tmp_path):
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode
    from openjiuwen.core.sys_operation.local.fs_operation import FsOperation
    from openjiuwen.harness.tools.todo import TodoListTool

    from jiuwenswarm.agents.harness.common.tools.deepresearch.todo_progress import ResearchTodoTarget

    fs = FsOperation("fs", OperationMode.LOCAL, "test", LocalWorkConfig())
    todo_tool = TodoListTool(SimpleNamespace(fs=lambda: fs), str(tmp_path))
    path = Path(todo_tool.get_file_path("S"))
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"plan_id": "P", "revision": 1, "todos": [
        {"id": "research", "content": "研究相关资料", "status": "in_progress"},
    ]}), encoding="utf-8")
    target = ResearchTodoTarget(todo_tool, "S", "P", asyncio.current_task())
    proc = _Proc([
        json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
        json.dumps({"agent": "outline", "content": "# 1. Scope"}),
        json.dumps({"__deepsearch_status__": "error", "error": "stop"}),
    ])
    push = AsyncMock()
    scope = dt._deepresearch_process_scope_ctx.set(("todo:research", "call-1"))
    mode = dt._deepresearch_main_agent_plan_ctx.set(True)
    try:
        with patch.object(dt, "WebSocketGatewayPushTransport", return_value=push):
            await dt._consume_stream(
                proc=proc, route={"request_id": "R", "channel_id": "CH", "session_id": "S"},
                action="resume", node="stopped", query="q", conversation_id="C1",
                file_name="", secrets=(), todo_context=(path, target),
            )
    finally:
        dt._deepresearch_main_agent_plan_ctx.reset(mode)
        dt._deepresearch_process_scope_ctx.reset(scope)

    payloads = [call.args[0]["payload"] for call in push.send_push.await_args_list]
    starts = [item for item in payloads if item.get("event_type") == "task.start"]
    assert starts[0]["task_content"] == "研究相关资料"
    assert starts[0]["task_id"] == "todo:research"
    assert "stream_source_id" not in starts[0]
    assert starts[1]["stream_source_id"].startswith("deepresearch:call-1:")
    assert not any(item.get("event_type") == "task.update" for item in payloads)


@pytest.mark.asyncio
async def test_stopped_resume_with_stage_hint_skips_early_stages():
    """停止续跑:阶段提示(brief_source_tracer→3)使进度列表直接从第三阶段
    进行中开始,不回退到第一步"研究主题澄清"转圈。"""
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps({"__deepsearch_status__": "error", "error": "stop"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    token = dt._deepresearch_stage_hint_ctx.set(3)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
            )
            await dt.deepresearch_stream._func(
                action="resume", conversation_id="C1", node="stopped"
            )
    finally:
        dt._deepresearch_stage_hint_ctx.reset(token)

    task_updates = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "task.update"
    ]
    # 不出现"第一阶段进行中"的回退帧
    assert not any(
        task.get("task_id") == "deepresearch_stage_1"
        and task.get("status") == "in_progress"
        for payload in task_updates
        for task in payload.get("tasks", [])
    )
    # 首个 task.update 快照:阶段1-2已完成、阶段3进行中
    assert task_updates, "expected at least one task.update snapshot"
    first = task_updates[0]["tasks"]
    assert first[0]["status"] == "completed"
    assert first[1]["status"] == "completed"
    assert first[2]["status"] == "in_progress"


@pytest.mark.asyncio
async def test_start_claim_stopped_resume_pushes_stage_hint_from_claim_node():
    """start 扫库认领续跑:阶段提示由认领分支按 claim node 推导,首个
    task.update 快照直接落在该节点所属阶段,不回退 stage1。

    回归实证(2026-10-16 日志):brief_html_reporter 停止后续跑,认领改写
    为 resume node='stopped' 但未设置阶段提示,resuming 分支取默认
    stage=1,前端显示"回到 stage1 从头重跑"转圈 2 分 45 秒后直跳全部
    完成。
    """
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C-CLM"}),
            json.dumps({"__deepsearch_status__": "error", "error": "stop"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    claim = {
        "conversation_id": "C-CLM",
        "node": "brief_html_reporter",
        "stopped": True,
    }
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(dt, "_claim_start_snapshot", AsyncMock(return_value=claim))
        )
        await dt.deepresearch_stream._func(
            action="start", query="研究智能家电竞争格局"
        )

    task_updates = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "task.update"
    ]
    # brief_html_reporter 属最终报告节点:阶段 1-3 已完成、阶段 4 进行中
    assert not any(
        task.get("task_id") == "deepresearch_stage_1"
        and task.get("status") == "in_progress"
        for payload in task_updates
        for task in payload.get("tasks", [])
    )
    assert task_updates, "expected at least one task.update snapshot"
    first = task_updates[0]["tasks"]
    assert first[0]["status"] == "completed"
    assert first[1]["status"] == "completed"
    assert first[2]["status"] == "completed"
    assert first[3]["status"] == "in_progress"


@pytest.mark.asyncio
async def test_stopped_resume_without_hint_keeps_legacy_stage_one():
    """停止续跑:认领侧未提供阶段提示(旧路径/直调) → 维持回退第一步的
    原有行为,不因本次改动产生回归。"""
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "resuming", "conversation_id": "C1"}),
            json.dumps({"__deepsearch_status__": "error", "error": "stop"}),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        await dt.deepresearch_stream._func(
            action="resume", conversation_id="C1", node="stopped"
        )

    task_updates = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "task.update"
    ]
    assert any(
        task.get("task_id") == "deepresearch_stage_1"
        and task.get("status") == "in_progress"
        for payload in task_updates
        for task in payload.get("tasks", [])
    )


def test_artifact_bundle_ignores_blank_and_unapproved_companions():
    bundle = dt._build_related_artifact_bundle(
        {
            "raw_report_path": " ",
            "citations_preview_path": "/hidden/preview.json",
            "citations_path": "/hidden/audit.json",
        },
        2,
    )
    assert bundle == {
        "schemaVersion": "1.0",
        "relatedArtifacts": [
            {
                "type": "citations_preview",
                "path": "/hidden/preview.json",
                "contentType": "application/json",
                "schemaVersion": "1.1",
                "relatedToPathIndex": 2,
            }
        ],
    }

@pytest.mark.asyncio
async def test_offline_html_uses_verified_snapshot_and_preserves_occupied_output(
    tmp_path: Path,
):
    markdown = tmp_path / "report.md"
    markdown.write_text("mutated source", encoding="utf-8")
    generated = await dt._generate_report_html({}, markdown, "verified snapshot")
    assert generated is not None
    result, html_style_status, html_style_phase, html_style_reason_code = generated
    assert html_style_status == "fallback"
    assert html_style_phase is None
    assert html_style_reason_code is None
    rendered = result.read_text(encoding="utf-8")
    assert "verified snapshot" in rendered
    assert "mutated source" not in rendered

    result.write_text("protected", encoding="utf-8")
    second = await dt._generate_report_html({}, markdown, "new content")
    assert second is None
    assert result.read_text(encoding="utf-8") == "protected"


@pytest.mark.asyncio
async def test_styled_html_uses_isolated_bridge_as_primary(tmp_path: Path):
    markdown = tmp_path / "report.md"
    archive = tmp_path / "styled.zip"
    archive.write_bytes(
        base64.b64decode(
            _zip_payload([
                ("report_bundle/report.html", b"<h1>styled</h1>", None),
            ]),
            validate=True,
        )
    )
    observed = {}

    @asynccontextmanager
    async def bridge(**kwargs):
        observed.update(kwargs)
        yield SimpleNamespace(
            path=archive,
            style_status="fallback",
            style_phase="invoke_llm",
            style_reason_code="llm_call_failed",
        )

    route = {
        "session_id": "S1",
        "service_id": "svc",
        "agent_id": "agent",
    }
    authorization = "Basic c3R5bGUtY2hpbGQ="
    runtime_config = {
        "LLM_SSL_VERIFY": "false",
        "TOOL_SSL_VERIFY": "true",
        "default_headers": json.dumps(
            {"Authorization": authorization, "X-Unrelated": "do-not-forward"}
        ),
    }
    with patch.object(dt, "_get_route", return_value=route), patch.object(
        dt, "_build_deepresearch_request_config",
        return_value=runtime_config,
    ), patch.object(
        dt, "_build_styled_export_llm_config",
        return_value={"general": {"api_key": "huawei-maas-session"}},
    ) as build_llm, patch.object(
        dt, "get_deepresearch_manager", return_value=Mock()
    ), patch.object(
        dt, "stylize_report_archive", bridge
    ):
        result = await dt._generate_report_html(
            {"response_content": "report"}, markdown, "offline"
        )

    assert result == (
        markdown.with_suffix(".html"),
        "fallback",
        "invoke_llm",
        "llm_call_failed",
    )
    assert result[0].read_text(encoding="utf-8") == "<h1>styled</h1>"
    assert observed["tls"] == {
        "LLM_SSL_VERIFY": False,
        "TOOL_SSL_VERIFY": True,
    }
    assert observed["session_id"] == "S1"
    assert observed["llm_auth"] == {
        "default_headers": json.dumps(
            {"Authorization": authorization},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    }
    build_llm.assert_called_once_with(runtime_config)


@pytest.mark.asyncio
async def test_styled_html_primary_does_not_require_offline_markdown(tmp_path: Path):
    markdown = tmp_path / "report.md"
    archive = tmp_path / "styled.zip"
    archive.write_bytes(
        base64.b64decode(
            _zip_payload([
                ("report_bundle/report.html", b"<h1>styled</h1>", None),
            ]),
            validate=True,
        )
    )
    bridge_calls = 0

    @asynccontextmanager
    async def bridge(**_kwargs):
        nonlocal bridge_calls
        bridge_calls += 1
        yield SimpleNamespace(path=archive, style_status="applied")

    route = {"session_id": "S1", "service_id": "svc", "agent_id": "agent"}
    with patch.object(dt, "_get_route", return_value=route), patch.object(
        dt,
        "_build_deepresearch_request_config",
        return_value={"LLM_SSL_VERIFY": "false", "TOOL_SSL_VERIFY": "true"},
    ), patch.object(dt, "_build_styled_export_llm_config", return_value={}), patch.object(
        dt, "get_deepresearch_manager", return_value=Mock()
    ), patch.object(dt, "stylize_report_archive", bridge):
        result = await dt._generate_report_html(
            {"response_content": "report"}, markdown, None
        )

    assert bridge_calls == 1
    assert result == (markdown.with_suffix(".html"), "applied", None, None)
    assert result[0].read_text(encoding="utf-8") == "<h1>styled</h1>"


@pytest.mark.asyncio
async def test_styled_html_missing_maas_auth_falls_back_without_starting_bridge(
    tmp_path: Path,
):
    markdown = tmp_path / "report.md"
    bridge = Mock()
    with patch.object(
        dt,
        "_build_deepresearch_request_config",
        return_value={"LLM_SSL_VERIFY": "false", "TOOL_SSL_VERIFY": "false"},
    ), patch.object(
        dt,
        "_build_styled_export_llm_config",
        return_value={"general": {"api_key": "huawei-maas-session"}},
    ), patch.object(
        dt, "get_deepresearch_manager", return_value=Mock()
    ), patch.object(
        dt, "stylize_report_archive", bridge
    ):
        result = await dt._generate_report_html({}, markdown, "offline report")

    assert result == (markdown.with_suffix(".html"), "fallback", None, None)
    assert "offline report" in result[0].read_text(encoding="utf-8")
    bridge.assert_not_called()


@pytest.mark.asyncio
async def test_styled_html_cancellation_never_falls_back(tmp_path: Path):
    markdown = tmp_path / "report.md"

    @asynccontextmanager
    async def cancelled(**_kwargs):
        raise asyncio.CancelledError
        yield

    with patch.object(
        dt, "_build_deepresearch_request_config",
        return_value={"LLM_SSL_VERIFY": "false", "TOOL_SSL_VERIFY": "false"},
    ), patch.object(
        dt, "_build_styled_export_llm_config", return_value={"general": {}}
    ), patch.object(dt, "get_deepresearch_manager", return_value=Mock()), patch.object(
        dt, "stylize_report_archive", cancelled
    ), pytest.raises(asyncio.CancelledError):
        await dt._generate_report_html({}, markdown, "must not render")
    assert not markdown.with_suffix(".html").exists()


@pytest.mark.asyncio
async def test_ordered_stage_gateway_updates_reach_completed_todo_snapshot(tmp_path: Path):
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps({"agent": "outline", "content": "# 1. Scope"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": "final"},
                }
            ),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    persist = AsyncMock(return_value=True)
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=tmp_path / "todo.json"))
        stack.enter_context(patch.object(dt, "persist_deepresearch_task_update", persist))
        stack.enter_context(patch.object(dt, "capture_deepresearch_todo_target", AsyncMock(return_value=object())))
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
    assert outcome["status"] == "completed"
    snapshots = [
        call.args[0]["payload"]
        for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "task.update"
    ]
    active = []
    for snapshot in snapshots:
        active.append(
            next(
                (
                    int(task["task_id"].rsplit("_", 1)[-1])
                    for task in snapshot["tasks"]
                    if task["status"] == "in_progress"
                ),
                None,
            )
        )
    assert active == sorted(active, key=lambda value: 99 if value is None else value)
    assert active[-1] is None
    assert persist.await_count > 0


@pytest.mark.asyncio
async def test_completed_report_with_32_charts_publishes_real_files(tmp_path: Path):
    image_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jV1EAAAAASUVORK5CYII="
    )
    charts = [
        {
            "chart_id": f"chart-{index}",
            "chart_title": f"Chart {index}",
            "base64": base64.b64encode(image_bytes).decode("ascii"),
        }
        for index in range(32)
    ]
    proc = _Proc([
        json.dumps({
            "agent": "sub_reporter",
            "section_idx": "1",
            "section_total": 1,
            "event": "summary_response",
            "content": "SUCCESS",
        }),
        json.dumps({
            "__deepsearch_status__": "completed",
            "conversation_id": "C1",
            "final_result": {
                "response_content": "# Report\n\n" + "\n".join(
                    f"(#insertChart:{chart['chart_id']})" for chart in charts
                ),
                "chart_messages": charts,
            },
        }),
    ])
    route = {
        "request_id": "R", "channel_id": "CH", "session_id": "S",
        "service_id": "default", "agent_id": "default",
    }
    push = AsyncMock()
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=route):
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_cwd", return_value=str(tmp_path)))
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=tmp_path / "todo.json"))
        # Avoid model calls while exercising real Markdown/HTML publication.
        stack.enter_context(patch.object(
            dt, "stylize_report_archive",
            side_effect=DeepResearchRuntimeError("offline_test"),
        ))
        outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))

    assert outcome["status"] == "completed", outcome
    deliveries = [
        call.args[0]["payload"] for call in push.send_push.await_args_list
        if call.args[0]["payload"].get("event_type") == "chat.file"
    ]
    assert len(deliveries) == 1
    files = {item["mime_type"]: Path(item["path"]) for item in deliveries[0]["files"]}
    markdown = files["text/markdown"]
    html = files["text/html"]
    snapshot = json.loads(markdown.with_suffix(".final-result.json").read_text(encoding="utf-8"))
    assert len(snapshot["chart_messages"]) == 32
    rendered = html.read_text(encoding="utf-8")
    for message in snapshot["chart_messages"]:
        asset = markdown.parent / message["artifact_path"]
        assert asset.read_bytes() == image_bytes
        assert message["artifact_path"] in rendered
    assert markdown.with_suffix(".provenance.json").is_file()


def test_windows_path_publication_backend_avoids_directory_descriptors(
    tmp_path: Path,
):
    final_result = {
        "response_content": "# Windows Report",
        "infer_messages": [],
        "chart_messages": [],
    }
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)), patch.object(
        dt, "_uses_windows_path_publication", return_value=True
    ), patch.object(os, "supports_dir_fd", set()):
        report = Path(dt._write_report_markdown(final_result, "Windows", "C1"))
    assert report.is_file()
    assert report.with_suffix(".provenance.json").is_file()
    assert report.with_suffix(".final-result.json").is_file()


def test_windows_path_publication_never_overwrites_existing_html_or_assets(
    tmp_path: Path,
):
    bundle = _styled_bundle(tmp_path / "staging")
    output = tmp_path / "output"
    output.mkdir()
    html = output / "report.html"
    html.write_text("keep", encoding="utf-8")
    with patch.object(dt, "_uses_windows_path_publication", return_value=True), patch.object(
        os, "supports_dir_fd", set()
    ):
        with pytest.raises(FileExistsError):
            dt._install_styled_bundle(bundle, html)
    assert html.read_text(encoding="utf-8") == "keep"
    assert not (output / "report_html_infer").exists()
    assert not (output / "report_html_charts").exists()


def test_report_publication_reallocates_after_asset_namespace_collision(
    tmp_path: Path,
):
    occupied = tmp_path / "Report-v1_infer"
    occupied.mkdir()
    (occupied / "keep").write_text("keep", encoding="utf-8")
    final_result = {
        "response_content": "# Report\n\n[analysis](#inference:1)",
        "infer_messages": [
            {
                "id": "1",
                "html_base64": __import__("base64").b64encode(b"<p>analysis</p>").decode(),
            }
        ],
        "chart_messages": [],
    }
    with patch.object(dt, "get_cwd", return_value=str(tmp_path)):
        report = Path(dt._write_report_markdown(final_result, "Report", "C1"))
    assert report.name == "Report-2-v1.md"
    assert (occupied / "keep").read_text(encoding="utf-8") == "keep"


def test_exclusive_writes_remove_owned_partial_after_fsync_failure(
    tmp_path: Path,
):
    direct = tmp_path / "direct.bin"
    with patch.object(dt.os, "fsync", side_effect=OSError("disk failed")):
        with pytest.raises(OSError, match="disk failed"):
            dt._exclusive_write(direct, b"partial")
    assert not direct.exists()

    root_fd, _ = dt._open_output_root(tmp_path)
    if root_fd is not None:
        try:
            with patch.object(dt.os, "fsync", side_effect=OSError("disk failed")):
                with pytest.raises(OSError, match="disk failed"):
                    dt._exclusive_write_at(root_fd, "at.bin", b"partial")
        finally:
            os.close(root_fd)
        assert not (tmp_path / "at.bin").exists()


def test_zip_validation_failure_does_not_create_destination(tmp_path: Path):
    destination = tmp_path / "destination"
    payload = _zip_payload(
        [
            ("report_bundle/report.html", b"ok", None),
            ("../escape", b"bad", None),
        ]
    )
    with pytest.raises(ValueError, match="unsafe ZIP"):
        dt._extract_styled_bundle(payload, destination)
    assert not destination.exists()


@pytest.mark.parametrize(
    "entries",
    [
        [
            ("report_bundle/report.html", b"ok", None),
            ("report_bundle/Caf\u00e9.txt", b"a", None),
            ("report_bundle/Cafe\u0301.txt", b"b", None),
        ],
        [
            ("report_bundle/report.html", b"ok", None),
            ("report_bundle/A.txt", b"a", None),
            ("report_bundle/a.TXT", b"b", None),
        ],
        [
            ("report_bundle/report.html", b"ok", None),
            ("report_bundle/node", b"file", None),
            ("report_bundle/node/child.txt", b"child", None),
        ],
    ],
)
def test_zip_namespace_conflicts_fail_before_destination_creation(
    tmp_path: Path,
    entries: list[tuple[str, bytes, int | None]],
):
    destination = tmp_path / "destination"
    with pytest.raises(ValueError):
        dt._extract_styled_bundle(_zip_payload(entries), destination)
    assert not destination.exists()


def test_zip_extraction_retries_short_writes(tmp_path: Path):
    destination = tmp_path / "destination"
    payload = _zip_payload(
        [("report_bundle/report.html", b"abcdefghij", None)]
    )
    original_write = os.write
    calls = 0

    def short_write(descriptor: int, data: bytes) -> int:
        nonlocal calls
        calls += 1
        amount = max(1, len(data) // 2)
        return original_write(descriptor, data[:amount])

    with patch.object(dt.os, "write", side_effect=short_write):
        bundle = dt._extract_styled_bundle(payload, destination)
    assert calls > 1
    assert (bundle / "report.html").read_bytes() == b"abcdefghij"


def test_zip_zero_write_rolls_back_owned_destination(tmp_path: Path):
    destination = tmp_path / "destination"
    payload = _zip_payload(
        [("report_bundle/report.html", b"content", None)]
    )
    with patch.object(dt.os, "write", return_value=0):
        with pytest.raises(OSError, match="ZIP output write failed"):
            dt._extract_styled_bundle(payload, destination)
    assert not destination.exists()


def test_zip_second_member_read_failure_rolls_back_entire_destination(
    tmp_path: Path,
):
    destination = tmp_path / "destination"
    payload = _zip_payload(
        [
            ("report_bundle/report.html", b"ok", None),
            ("report_bundle/second.txt", b"second", None),
        ]
    )
    original_read = zipfile.ZipExtFile.read

    def fail_second(source, *args, **kwargs):
        if str(getattr(source, "name", "")).endswith("second.txt"):
            raise zipfile.BadZipFile("CRC mismatch")
        return original_read(source, *args, **kwargs)

    with patch.object(zipfile.ZipExtFile, "read", fail_second):
        with pytest.raises(zipfile.BadZipFile, match="CRC mismatch"):
            dt._extract_styled_bundle(payload, destination)
    assert not destination.exists()


@pytest.mark.skipif(
    os.name == "nt",
    reason="concurrent destination swap requires POSIX rename-while-open semantics",
)
def test_zip_rollback_preserves_concurrent_destination_replacement(
    tmp_path: Path,
):
    destination = tmp_path / "destination"
    moved_owned = tmp_path / "moved-owned"
    payload = _zip_payload(
        [("report_bundle/report.html", b"content", None)]
    )

    def replace_then_fail(_descriptor: int, _data: bytes) -> int:
        destination.rename(moved_owned)
        destination.mkdir()
        (destination / "foreign").write_text("keep", encoding="utf-8")
        raise OSError("write failed")

    with patch.object(dt.os, "write", side_effect=replace_then_fail):
        with pytest.raises(OSError, match="write failed"):
            dt._extract_styled_bundle(payload, destination)
    assert (destination / "foreign").read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(
    os.name == "nt",
    reason="concurrent destination swap requires POSIX rename-while-open semantics",
)
def test_zip_rollback_preserves_swap_after_owned_tree_cleanup(tmp_path: Path):
    destination = tmp_path / "destination"
    moved_owned = tmp_path / "moved-owned"
    payload = _zip_payload(
        [("report_bundle/report.html", b"content", None)]
    )
    original_clear = dt._clear_owned_directory_fd
    swapped = False

    def clear_then_swap(descriptor: int) -> None:
        nonlocal swapped
        original_clear(descriptor)
        if not swapped and destination.exists():
            swapped = True
            destination.rename(moved_owned)
            destination.mkdir()
            (destination / "foreign").write_text("keep", encoding="utf-8")

    with patch.object(dt.os, "write", side_effect=OSError("write failed")), patch.object(
        dt, "_clear_owned_directory_fd", side_effect=clear_then_swap
    ):
        with pytest.raises(OSError, match="write failed"):
            dt._extract_styled_bundle(payload, destination)
    assert (destination / "foreign").read_text(encoding="utf-8") == "keep"


def test_zip_windows_fallback_extracts_and_rolls_back_by_identity(tmp_path: Path):
    destination = tmp_path / "destination"
    payload = _zip_payload(
        [("report_bundle/report.html", b"content", None)]
    )
    original_open = os.open

    def windows_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            raise NotImplementedError("dir_fd unavailable")
        return original_open(path, flags, mode)

    with patch.object(dt, "_uses_windows_path_publication", return_value=True), patch.object(
        dt.os, "open", side_effect=windows_open
    ):
        bundle = dt._extract_styled_bundle(payload, destination)
    assert (bundle / "report.html").read_bytes() == b"content"

    failed = tmp_path / "failed"
    with patch.object(dt, "_uses_windows_path_publication", return_value=True), patch.object(
        dt.os, "open", side_effect=windows_open
    ), patch.object(dt.os, "write", side_effect=OSError("write failed")):
        with pytest.raises(OSError, match="write failed"):
            dt._extract_styled_bundle(payload, failed)
    assert not failed.exists()


def test_zip_windows_fallback_writes_members_in_binary_mode(
    tmp_path: Path, monkeypatch
):
    destination = tmp_path / "destination"
    member_payload = b"line-1\nline-2\x1a"
    payload = _zip_payload(
        [("report_bundle/report.html", member_payload, None)]
    )
    binary_flag = 1 << 29
    real_binary = getattr(os, "O_BINARY", 0)
    opened_flags: dict[int, int] = {}
    original_open = os.open
    original_write = os.write

    def windows_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            raise NotImplementedError("dir_fd unavailable")
        # Keep the real CRT binary bit on the actual open; the fake bit only
        # drives the translation expectations of windows_write below.
        descriptor = original_open(
            path, (flags & ~binary_flag) | real_binary, mode
        )
        opened_flags[descriptor] = flags
        return descriptor

    def windows_write(descriptor: int, data: bytes) -> int:
        raw = bytes(data)
        if opened_flags[descriptor] & binary_flag:
            return original_write(descriptor, raw)
        translated = raw.replace(b"\n", b"\r\n")
        assert original_write(descriptor, translated) == len(translated)
        return len(raw)

    monkeypatch.setattr(dt.os, "O_BINARY", binary_flag, raising=False)
    monkeypatch.setattr(dt.os, "open", windows_open)
    monkeypatch.setattr(dt.os, "write", windows_write)

    with patch.object(dt, "_uses_windows_path_publication", return_value=True):
        bundle = dt._extract_styled_bundle(payload, destination)

    assert (bundle / "report.html").read_bytes() == member_payload


def test_regular_file_reader_uses_binary_mode_on_windows(
    tmp_path: Path, monkeypatch
):
    source = tmp_path / "styled.zip"
    payload = b"prefix\r\nsuffix\x1atail"
    source.write_bytes(payload)
    binary_flag = 1 << 29
    real_binary = getattr(os, "O_BINARY", 0)
    opened_flags: dict[int, int] = {}
    original_open = os.open
    original_read = os.read

    def windows_open(path, flags, mode=0o777, **kwargs):
        # Keep the real CRT binary bit on the actual open; the fake bit only
        # drives the translation expectations of windows_read below.
        descriptor = original_open(
            path, (flags & ~binary_flag) | real_binary, mode, **kwargs
        )
        opened_flags[descriptor] = flags
        return descriptor

    def windows_read(descriptor: int, size: int) -> bytes:
        raw = original_read(descriptor, size)
        if opened_flags[descriptor] & binary_flag:
            return raw
        return raw.split(b"\x1a", 1)[0].replace(b"\r\n", b"\n")

    monkeypatch.setattr(dt.os, "O_BINARY", binary_flag, raising=False)
    monkeypatch.setattr(dt.os, "open", windows_open)
    monkeypatch.setattr(dt.os, "read", windows_read)

    assert dt._read_regular_file(
        source, limit=len(payload), label="styled report archive"
    ) == payload


@pytest.mark.asyncio
async def test_spawn_and_child_env_use_same_resolved_interpreter():
    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error": "done"})])
    executable = Path("/runtime/bin/python")
    env_builder = Mock(return_value={"PATH": "/runtime/bin"})
    spawn = AsyncMock(return_value=proc)
    with patch.object(dt, "resolve_python_executable", return_value=executable) as resolve, patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config()), patch.object(
        dt, "_build_deepresearch_child_env", env_builder
    ), patch("asyncio.create_subprocess_exec", new=spawn):
        await dt.deepresearch_stream._func(action="start", query="q")
    assert resolve.call_count == 1
    assert env_builder.call_args.kwargs["executable"] == executable
    assert spawn.await_args.args[0] == str(executable)


@pytest.mark.asyncio
async def test_child_stderr_and_error_are_bounded_and_secret_redacted(caplog):
    secrets = {
        "LLM_API_KEY": "llm-super-secret",
        "WEB_SEARCH_API_KEY": "search-super-secret",
        "default_headers": "header-super-secret",
    }
    config = _valid_config(**secrets)
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "BAD/CODE\n" + "X" * 200,
                    "error": (
                        "provider failed "
                        + secrets["LLM_API_KEY"]
                        + " "
                        + secrets["WEB_SEARCH_API_KEY"]
                        + " "
                        + secrets["default_headers"]
                        + "Y" * 5000
                    ),
                }
            )
        ],
        stderr=("stderr " + " ".join(secrets.values())).encode(),
    )
    patches = list(_stream_patches(proc))
    patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=config)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        outcome_text = await dt.deepresearch_stream._func(action="start", query="q")
    outcome = json.loads(outcome_text)
    combined = outcome_text + "\n" + caplog.text
    assert all(secret not in combined for secret in secrets.values())
    assert outcome["error_code"] == "workflow_error"
    assert len(outcome["error"]) <= dt.DEEPRESEARCH_ERROR_TEXT_MAX_CHARS
    assert len(outcome["stderr_tail"]) <= dt.DEEPRESEARCH_STDERR_OUTCOME_MAX_CHARS


@pytest.mark.asyncio
async def test_action_and_interaction_errors_do_not_echo_untrusted_input():
    action = "secret-action-token"
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ):
        action_result = await dt.deepresearch_stream._func(action=action)
    assert action not in action_result

    interaction = '{"status":"secret-status-token","answers":[]}'
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ):
        interaction_result = await dt.deepresearch_stream._func(
            action="resume",
            conversation_id="C1",
            node="feedback_handler",
            interaction_result=interaction,
        )
    assert "secret-status-token" not in interaction_result


@pytest.mark.asyncio
async def test_deep_or_invalid_utf8_stdout_returns_fixed_protocol_error():
    deep = "[" * 200 + "0" + "]" * 200
    for payload in (deep.encode() + b"\n", b'{"bad":"\xff"}\n'):
        proc = _Proc([])
        proc.stdout = _Reader(payload)
        patches = _stream_patches(proc)
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            outcome_text = await dt.deepresearch_stream._func(action="start", query="q")
        outcome = json.loads(outcome_text)
        assert outcome["error_code"] == "stream_protocol_invalid"
        assert outcome["error"] == "DeepResearch stream protocol is invalid"
        assert "xff" not in outcome_text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("marker", "expected_status"),
    [
        ({"__deepsearch_status__": "error", "error": "failed"}, "error"),
        (
            {
                "__deepsearch_status__": "interrupted",
                "agent": "feedback_handler",
                "conversation_id": "C1",
            },
            "interrupted",
        ),
    ],
)
async def test_untrack_failure_preserves_terminal_outcome_and_progress_cleanup(
    marker: dict[str, object], expected_status: str, caplog
):
    proc = _Proc([json.dumps(marker)])
    manager = Mock()
    manager.untrack_process.side_effect = RuntimeError("untrack secret payload")
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    patches = _stream_patches(proc)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
        stack.enter_context(patch.object(dt, "_create_progress_artifact", return_value=artifact))
        stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )
    assert outcome["status"] == expected_status
    remove.assert_called_once_with(artifact)
    assert "untrack secret payload" not in caplog.text


@pytest.mark.asyncio
async def test_untrack_failure_cannot_override_cancel_or_progress_cleanup():
    proc = _CancellationProc()
    manager = Mock()
    manager.untrack_process.side_effect = RuntimeError("untrack failed")
    artifact = dt._ProgressArtifact(Path("/private/progress"), (1, 2), (3, 4))
    remove = Mock()
    patches = _stream_patches(proc)

    async def invoke():
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(dt, "get_deepresearch_manager", return_value=manager)
            )
            stack.enter_context(
                patch.object(dt, "_create_progress_artifact", return_value=artifact)
            )
            stack.enter_context(patch.object(dt, "_remove_progress_artifact", remove))
            await dt.deepresearch_stream._func(action="start", query="q")

    task = asyncio.create_task(invoke())
    for _ in range(100):
        if manager.track_process.called:
            break
        await asyncio.sleep(0)
    task.cancel()
    for _ in range(100):
        if proc.terminated:
            break
        await asyncio.sleep(0)
    proc.release_wait.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    remove.assert_called_once_with(artifact)


@pytest.mark.asyncio
async def test_child_secrets_are_redacted_before_gateway_todo_state_and_prompt(
    tmp_path: Path, caplog
):
    secret = "request-scoped-super-secret"
    config = _valid_config(
        LLM_API_KEY=secret,
        WEB_SEARCH_API_KEY="search-scoped-super-secret",
        default_headers="header-scoped-super-secret",
    )
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps(
                {
                    "agent": "outline",
                    "content": {
                        "title": f"outline {secret}",
                        "sections": [{"title": secret, secret: "nested outline"}],
                    },
                    "reasoning_content": f"reasoning {secret}",
                }
            ),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "section_title": f"section {secret}",
                    "content": f"section reasoning {secret}",
                    "event": "start",
                }
            ),
            json.dumps(
                {
                    "agent": "question_generator",
                    "message_type": "message_chunk",
                    "message_id": "Q1",
                    "content": f"native question {secret}",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                    "questions": [
                        {secret: f"native {secret}", "nested": {"value": secret}}
                    ],
                }
            ),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    persist = Mock(return_value=True)
    patches = list(_stream_patches(proc, route=route))
    patches[2] = patch.object(
        dt, "_build_deepresearch_request_config", return_value=config
    )
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(
                dt, "deepresearch_todo_path", return_value=tmp_path / "todo.json"
            )
        )
        stack.enter_context(
            patch.object(dt, "persist_deepresearch_task_update", persist)
        )
        outcome_text = await dt.deepresearch_stream._func(
            action="start", query=f"query {secret}"
        )

    gateway_text = json.dumps(
        [call.args[0] for call in push.send_push.await_args_list],
        ensure_ascii=False,
    )
    todo_text = json.dumps(
        [call.args[0] for call in persist.call_args_list], ensure_ascii=False
    )
    combined = "\n".join((gateway_text, todo_text, outcome_text, caplog.text))
    for value in dt._config_secret_values(config):
        assert value not in combined
    outcome = json.loads(outcome_text)
    assert outcome["status"] == "interrupted"
    assert "[REDACTED]" in combined
    assert any(
        call.args[0]["payload"].get("event_type") == "chat.reasoning"
        for call in push.send_push.await_args_list
    )


@pytest.mark.asyncio
async def test_secret_redaction_key_collision_fails_closed_before_gateway():
    secret = "request-secret-key"
    config = _valid_config(LLM_API_KEY=secret)
    proc = _Proc(
        [
            json.dumps(
                {
                    "agent": "outline",
                    secret: "first",
                    "[REDACTED]": "second",
                }
            )
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    patches = list(_stream_patches(proc, route=route))
    patches[2] = patch.object(
        dt, "_build_deepresearch_request_config", return_value=config
    )
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        outcome = json.loads(
            await dt.deepresearch_stream._func(action="start", query="q")
        )
    assert outcome == {
        "status": "error",
        "error_code": "stream_protocol_invalid",
        "error": "DeepResearch stream protocol is invalid",
        "returncode": 0,
    }
    push.send_push.assert_not_awaited()


def test_outline_title_cache_is_bounded_for_many_tenants_and_conversations():
    with dt._OUTLINE_TITLE_CACHES_GUARD:
        dt._OUTLINE_TITLE_CACHES.clear()
    try:
        route = {
            "service_id": "service",
            "agent_id": "agent",
            "session_id": "session",
        }
        for index in range(dt.DEEPRESEARCH_OUTLINE_CACHE_CONVERSATIONS + 25):
            dt._cache_outline_titles(
                route,
                f"conversation-{index}",
                {"1": f"section-{index}"},
            )
        key = ("service", "agent", "session")
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            assert len(dt._OUTLINE_TITLE_CACHES[key]) == (
                dt.DEEPRESEARCH_OUTLINE_CACHE_CONVERSATIONS
            )

        for index in range(dt.DEEPRESEARCH_OUTLINE_CACHE_TENANTS + 25):
            dt._cache_outline_titles(
                {
                    "service_id": f"service-{index}",
                    "agent_id": "agent",
                    "session_id": "session",
                },
                "conversation",
                {"1": "section"},
            )
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            assert len(dt._OUTLINE_TITLE_CACHES) <= (
                dt.DEEPRESEARCH_OUTLINE_CACHE_TENANTS
            )
    finally:
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_outline_title_cache_rejects_oversized_titles_and_terminal_clear():
    with dt._OUTLINE_TITLE_CACHES_GUARD:
        dt._OUTLINE_TITLE_CACHES.clear()
    route = {
        "service_id": "service",
        "agent_id": "agent",
        "session_id": "session",
    }
    try:
        dt._cache_outline_titles(
            route,
            "oversized",
            {
                str(index): "x"
                for index in range(dt.DEEPRESEARCH_OUTLINE_CACHE_TITLES + 1)
            },
        )
        key = ("service", "agent", "session")
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            assert "oversized" not in dt._OUTLINE_TITLE_CACHES.get(key, {})

        dt._cache_outline_titles(route, "terminal", {"1": "section"})
        assert dt._get_cached_outline_titles(route, "terminal") == {
            "1": "section"
        }
        dt._clear_outline_title_cache(route, "terminal")
        assert dt._get_cached_outline_titles(route, "terminal") == {}
    finally:
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("secret", "terminal_status"),
    [
        ("error", "error"),
        ("status", "error"),
        ("completed", "completed"),
        ("interrupted", "interrupted"),
        ("agent", "interrupted"),
    ],
)
async def test_protocol_control_keys_and_values_survive_secret_redaction(
    tmp_path: Path, secret: str, terminal_status: str
):
    free_text = f"free-prefix-{secret}-free-suffix"
    extension_key = f"extension-{secret}-field"
    config = _valid_config(LLM_API_KEY=secret)
    if terminal_status == "completed":
        lines = [
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {"response_content": free_text},
                    extension_key: free_text,
                }
            ),
        ]
    elif terminal_status == "interrupted":
        lines = [
            json.dumps(
                {
                    "__deepsearch_status__": "interrupted",
                    "agent": "feedback_handler",
                    "conversation_id": "C1",
                    "questions": [free_text],
                    extension_key: free_text,
                }
            )
        ]
    else:
        lines = [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "workflow_error",
                    "error": free_text,
                    extension_key: free_text,
                }
            )
        ]

    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    proc = _Proc(lines)
    push = AsyncMock()
    write_report = AsyncMock(
        return_value={"md": str(tmp_path / "report.md")}
    )
    patches = list(_stream_patches(proc, route=route))
    patches[2] = patch.object(
        dt, "_build_deepresearch_request_config", return_value=config
    )
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=push)
        )
        stack.enter_context(
            patch.object(dt, "_write_report_artifacts_stream", new=write_report)
        )
        outcome_text = await dt.deepresearch_stream._func(
            action="start", query="q"
        )

    outcome = json.loads(outcome_text)
    assert outcome["status"] == terminal_status
    if terminal_status == "error":
        assert outcome["error_code"] == "workflow_error"
        assert "error" in outcome
    if terminal_status == "interrupted":
        assert outcome["node_id"] == "feedback_handler"
    assert free_text not in outcome_text
    assert extension_key not in outcome_text
    assert "[REDACTED]" in outcome_text or terminal_status == "completed"
    gateway_text = json.dumps(
        [call.args[0] for call in push.send_push.await_args_list],
        ensure_ascii=False,
    )
    assert free_text not in gateway_text
    assert extension_key not in gateway_text
    if terminal_status == "completed":
        written = json.dumps(write_report.await_args.args[0], ensure_ascii=False)
        assert free_text not in written
        assert "[REDACTED]" in written


@pytest.mark.parametrize("swap_point", ["after_root_open", "after_first_write"])
@pytest.mark.skipif(
    os.name == "nt",
    reason="held-destination swap requires POSIX rename-while-open semantics",
)
def test_posix_zip_extraction_stays_on_held_destination_when_name_is_swapped(
    tmp_path: Path, swap_point: str
):
    destination = tmp_path / "destination"
    moved_owned = tmp_path / "moved-owned"
    outside = tmp_path / "outside"
    outside.mkdir()
    payload = _zip_payload(
        [
            ("report_bundle/report.html", b"report", None),
            ("report_bundle/second.txt", b"second", None),
        ]
    )
    original_open = os.open
    original_write_all = dt._write_all
    swapped = False

    def swap_destination() -> None:
        nonlocal swapped
        if swapped:
            return
        swapped = True
        destination.rename(moved_owned)
        destination.symlink_to(outside, target_is_directory=True)

    def observed_open(path, flags, mode=0o777, *, dir_fd=None):
        descriptor = original_open(path, flags, mode, dir_fd=dir_fd)
        if (
            swap_point == "after_root_open"
            and not swapped
            and path == destination.name
            and dir_fd is not None
            and stat.S_ISDIR(os.fstat(descriptor).st_mode)
        ):
            swap_destination()
        return descriptor

    def observed_write_all(descriptor: int, data: bytes) -> int:
        written = original_write_all(descriptor, data)
        if swap_point == "after_first_write" and not swapped:
            swap_destination()
        return written

    with patch.object(dt, "_uses_windows_path_publication", return_value=False), patch.object(
        dt.os, "open", side_effect=observed_open
    ), patch.object(dt, "_write_all", side_effect=observed_write_all):
        with pytest.raises(OSError, match="ZIP destination changed"):
            dt._extract_styled_bundle(payload, destination)

    assert swapped
    assert destination.is_symlink()
    assert destination.resolve() == outside.resolve()
    assert list(outside.iterdir()) == []
    assert moved_owned.is_dir()
    assert list(moved_owned.iterdir()) == []

# --- Todo 3: outline_interaction resume resolver tests ---

def _outline_route() -> dict[str, str]:
    return {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }


def _three_section_outline() -> dict[str, Any]:
    return {
        "title": "AI Agent 架构",
        "thought": "从框架到部署",
        "sections": [
            {"id": "1", "title": "架构设计", "is_core_section": True, "description": "核心架构"},
            {"id": "2", "title": "部署方案", "format_requirements": "markdown"},
            {"id": "3", "title": "性能评估", "is_core_section": False, "description": "基准测试"},
        ],
    }


def _outline_interaction_result(selected: str, custom_input: str | None = None) -> str:
    payload: dict[str, Any] = {
        "request_id": "R1",
        "source": "deepresearch_stream",
        "answers": [
            {
                "question": "请审阅研究报告大纲",
                "selected_options": [selected],
                "custom_input": custom_input,
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False)


def test_resolve_outline_confirm_branch_returns_accepted_feedback() -> None:
    """outline_confirm -> interrupt_feedback=accepted, empty feedback string."""
    feedback = dt._resolve_outline_interaction_feedback(
        _outline_interaction_result("outline_confirm"),
        conversation_id="C1",
        route=_outline_route(),
    )
    parsed = json.loads(feedback)
    assert parsed["interrupt_feedback"] == "accepted"
    assert parsed["feedback"] == ""


def test_resolve_outline_confirm_accepts_live_ask_user_label() -> None:
    """The generic AskUser card returns its display label, not the UI-only id."""
    interaction_result = json.dumps(
        {
            "status": "answered",
            "answers": [
                {
                    "question": "请审阅生成的研究报告大纲，确认后将继续执行深度研究。",
                    "selected_options": ["确认大纲，继续研究"],
                    "custom_input": None,
                }
            ],
        },
        ensure_ascii=False,
    )

    feedback = dt._resolve_outline_interaction_feedback(
        interaction_result,
        conversation_id="C1",
        route=_outline_route(),
    )

    assert json.loads(feedback) == {
        "interrupt_feedback": "accepted",
        "feedback": "",
    }


def test_resolve_outline_skipped_result_defaults_to_accepted() -> None:
    """Outline timeout/skip follows the skill contract and continues research."""
    interaction_result = json.dumps(
        {
            "status": "skipped",
            "answers": [
                {
                    "question": "请审阅生成的研究报告大纲，确认后将继续执行深度研究。",
                    "selected_options": [],
                    "custom_input": None,
                }
            ],
        },
        ensure_ascii=False,
    )

    feedback = dt._resolve_outline_interaction_feedback(
        interaction_result,
        conversation_id="C1",
        route=_outline_route(),
    )

    assert json.loads(feedback) == {
        "interrupt_feedback": "accepted",
        "feedback": "",
    }


def test_resolve_outline_use_edited_updates_all_titles_and_preserves_other_fields() -> None:
    """outline_use_edited with matching page count -> revise_outline, all titles updated, other fields unchanged."""
    route = _outline_route()
    dt._cache_outline_json(route, "C1", _three_section_outline())
    try:
        edited_md = "### P1: NewA\n### P2: NewB\n### P3: NewC"
        feedback = dt._resolve_outline_interaction_feedback(
            _outline_interaction_result("outline_use_edited", custom_input=edited_md),
            conversation_id="C1",
            route=route,
        )
        parsed = json.loads(feedback)
        assert parsed["interrupt_feedback"] == "revise_outline"
        inner = json.loads(parsed["feedback"])
        assert inner["title"] == "AI Agent 架构"
        assert inner["sections"][0]["title"] == "NewA"
        assert inner["sections"][1]["title"] == "NewB"
        assert inner["sections"][2]["title"] == "NewC"
        # Preserve existing requirements while making the new scope explicit.
        assert inner["sections"][0]["is_core_section"] is True
        assert "核心架构" in inner["sections"][0]["description"]
        assert "NewA" in inner["sections"][0]["description"]
        assert inner["sections"][1]["format_requirements"] == "markdown"
        assert inner["sections"][2]["is_core_section"] is False
        # Cache not mutated (shallow copy returned by getter is the working surface)
        cached = dt._get_cached_outline_json(route, "C1")
        assert cached["sections"][0]["title"] == "架构设计"
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_edited_outline_removes_stale_planning_and_updates_research_scope() -> None:
    route = _outline_route()
    cached = _three_section_outline()
    cached["thought"] = "必须保留原来的章节标题，不得修改性能评估"
    cached["sections"][2]["section_focus"] = "performance"
    cached["sections"][2]["focus_dimensions"] = ["benchmarks"]
    with patch.object(dt, "_get_cached_outline_json", return_value=cached):
        packet = json.loads(dt._resolve_outline_interaction_feedback(
            _outline_interaction_result(
                "outline_use_edited", custom_input="### P1: 架构设计\n### P2: 部署方案\n### P3: 性能评估与受众群体"
            ), conversation_id="C1", route=route,
        ))

    edited = json.loads(packet["feedback"])
    assert "不得修改" not in edited["thought"]
    assert "性能评估与受众群体" in edited["thought"]
    assert "受众群体" in edited["sections"][2]["description"]
    assert "基准测试" in edited["sections"][2]["description"]
    assert edited["sections"][2]["focus_dimensions"] == []
    assert edited["sections"][2]["section_focus"] == ""
    assert edited["sections"][0]["description"] == "核心架构"
    assert cached["thought"].startswith("必须保留")
    assert cached["sections"][2]["title"] == "性能评估"
    assert '"before": "性能评估"' in packet["revision_comment"]
    assert '"after": "性能评估与受众群体"' in packet["revision_comment"]
    assert "时间范围" in packet["revision_comment"]
    assert "架构设计" in packet["revision_comment"]


def test_outline_revision_comment_explains_expanded_time_scope() -> None:
    cached = {
        "title": "笔记本调研", "thought": "保留精简版标题",
        "sections": [
            {"id": "1", "title": "热门笔记本电脑品牌分类", "description": "近一年热门品牌"},
            {"id": "2", "title": "各品牌热门销售型号", "description": "热门型号"},
            {"id": "3", "title": "热门型号受众群体分类", "description": "受众群体"},
        ],
    }
    with patch.object(dt, "_get_cached_outline_json", return_value=cached):
        packet = json.loads(dt._resolve_outline_interaction_feedback(
            _outline_interaction_result("outline_use_edited", custom_input=(
                "### P1: 近几年热门笔记本电脑品牌分类\n### P2: 各品牌热门销售型号\n### P3: 热门型号受众群体分类"
            )), conversation_id="C1", route=_outline_route(),
        ))

    assert packet["interrupt_feedback"] == "revise_outline"
    assert '"before": "热门笔记本电脑品牌分类"' in packet["revision_comment"]
    assert '"after": "近几年热门笔记本电脑品牌分类"' in packet["revision_comment"]
    assert "取消与新要求冲突的旧约束" in packet["revision_comment"]


def test_resolve_outline_use_edited_strips_core_section_suffix() -> None:
    """（重点） suffix in edited title is stripped before mapping to Section.title."""
    route = _outline_route()
    dt._cache_outline_json(route, "C1", _three_section_outline())
    try:
        edited_md = "### P1: 全新架构（重点）\n### P2: 部署方案"
        feedback = dt._resolve_outline_interaction_feedback(
            _outline_interaction_result("outline_use_edited", custom_input=edited_md),
            conversation_id="C1",
            route=route,
        )
        parsed = json.loads(feedback)
        inner = json.loads(parsed["feedback"])
        assert inner["sections"][0]["title"] == "全新架构"
        assert inner["sections"][1]["title"] == "部署方案"
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_resolve_outline_use_edited_cache_miss_raises_value_error() -> None:
    """No cached Outline JSON -> ValueError (fail closed)."""
    route = _outline_route()
    try:
        with pytest.raises(ValueError, match="cached"):
            dt._resolve_outline_interaction_feedback(
                _outline_interaction_result("outline_use_edited", custom_input="### P1: NewA"),
                conversation_id="C1",
                route=route,
            )
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_resolve_outline_use_edited_empty_cache_raises_value_error() -> None:
    """Empty dict cached (Todo 2 parse-failure path) -> ValueError (treat as cache miss)."""
    route = _outline_route()
    dt._cache_outline_json(route, "C1", {})
    try:
        with pytest.raises(ValueError, match="cached"):
            dt._resolve_outline_interaction_feedback(
                _outline_interaction_result("outline_use_edited", custom_input="### P1: NewA"),
                conversation_id="C1",
                route=route,
            )
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_resolve_outline_page_count_mismatch_updates_only_matching_indices() -> None:
    """Edited has fewer pages than cached -> only matching indices updated, unmatched sections untouched."""
    route = _outline_route()
    dt._cache_outline_json(route, "C1", _three_section_outline())
    try:
        edited_md = "### P1: NewA\n### P2: NewB"
        feedback = dt._resolve_outline_interaction_feedback(
            _outline_interaction_result("outline_use_edited", custom_input=edited_md),
            conversation_id="C1",
            route=route,
        )
        parsed = json.loads(feedback)
        inner = json.loads(parsed["feedback"])
        assert inner["sections"][0]["title"] == "NewA"
        assert inner["sections"][1]["title"] == "NewB"
        # Third section keeps original title (no add/remove)
        assert inner["sections"][2]["title"] == "性能评估"
        assert len(inner["sections"]) == 3
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_resolve_outline_page_count_more_than_cached_skips_out_of_range() -> None:
    """Edited has more pages than cached -> out-of-range pages skipped, no new sections added."""
    route = _outline_route()
    dt._cache_outline_json(route, "C1", _three_section_outline())
    try:
        edited_md = "### P1: NewA\n### P2: NewB\n### P3: NewC\n### P4: ShouldBeSkipped"
        feedback = dt._resolve_outline_interaction_feedback(
            _outline_interaction_result("outline_use_edited", custom_input=edited_md),
            conversation_id="C1",
            route=route,
        )
        parsed = json.loads(feedback)
        inner = json.loads(parsed["feedback"])
        assert len(inner["sections"]) == 3
        assert inner["sections"][0]["title"] == "NewA"
        assert inner["sections"][1]["title"] == "NewB"
        assert inner["sections"][2]["title"] == "NewC"
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


@pytest.mark.parametrize(
    "interaction_result",
    [
        "",
        "not-json",
        "[]",
        json.dumps({"status": "answered"}),  # missing answers
        json.dumps({"status": "answered", "answers": "not-a-list"}),
        json.dumps({"status": "answered", "answers": []}),
        json.dumps({"status": "answered", "answers": [{"selected_options": "not-a-list"}]}),
        json.dumps({"status": "answered", "answers": [{"selected_options": []}]}),
        json.dumps({"status": "answered", "answers": [{"selected_options": ["unknown_choice"]}]}),
        json.dumps({"status": "answered", "answers": [{"selected_options": ["outline_use_edited"], "custom_input": "no heading lines here"}]}),
    ],
)
def test_resolve_outline_malformed_result_raises_value_error(interaction_result: str) -> None:
    """All malformed interaction_result variants -> ValueError (fail closed, no auto-accept)."""
    route = _outline_route()
    dt._cache_outline_json(route, "C1", _three_section_outline())
    try:
        with pytest.raises(ValueError):
            dt._resolve_outline_interaction_feedback(
                interaction_result,
                conversation_id="C1",
                route=route,
            )
    finally:
        with dt._OUTLINE_JSON_CACHES_GUARD:
            dt._OUTLINE_JSON_CACHES.clear()
        with dt._OUTLINE_TITLE_CACHES_GUARD:
            dt._OUTLINE_TITLE_CACHES.clear()


def test_resolve_outline_unknown_choice_error_lists_valid_choices() -> None:
    """未知 selected_options 的报错必须列出全部合法值，避免调用方瞎猜参数。"""
    with pytest.raises(ValueError) as excinfo:
        dt._resolve_outline_interaction_feedback(
            _outline_interaction_result("definitely_not_a_choice"),
            conversation_id="C1",
            route=_outline_route(),
        )
    message = str(excinfo.value)
    assert "expected one of" in message
    assert "outline_confirm" in message
    assert "outline_use_edited" in message


def test_resolve_outline_cancel_status_returns_cancel_feedback() -> None:
    """AskUserQuestion status=cancelled -> interrupt_feedback=cancel, empty feedback."""
    feedback = dt._resolve_outline_interaction_feedback(
        json.dumps({"status": "cancelled", "answers": []}, ensure_ascii=False),
        conversation_id="C1",
        route=_outline_route(),
    )
    parsed = json.loads(feedback)
    assert parsed["interrupt_feedback"] == "cancel"
    assert parsed["feedback"] == ""


def test_resolve_outline_error_status_returns_cancel_feedback() -> None:
    """AskUserQuestion status=error -> interrupt_feedback=cancel (treat errors as user-initiated cancellation)."""
    feedback = dt._resolve_outline_interaction_feedback(
        json.dumps({"status": "error", "error": "ask_user_question timeout"}, ensure_ascii=False),
        conversation_id="C1",
        route=_outline_route(),
    )
    parsed = json.loads(feedback)
    assert parsed["interrupt_feedback"] == "cancel"
    assert parsed["feedback"] == ""


@pytest.mark.asyncio
async def test_outline_interaction_resume_invalid_result_does_not_spawn():
    """outline_interaction resume with malformed interaction_result returns outline_interaction_invalid_result and never spawns the subprocess."""
    spawn = AsyncMock()
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/bin/python")), patch.object(
        dt, "_resolve_run_script", return_value="/runner"
    ), patch("asyncio.create_subprocess_exec", new=spawn):
        outcome = json.loads(
            await dt.deepresearch_stream._func(
                action="resume",
                conversation_id="C1",
                node="outline_interaction",
                interaction_result="not-json",
            )
        )

    assert outcome["error_code"] == "outline_interaction_invalid_result"
    assert outcome["status"] == "error"
    spawn.assert_not_awaited()


def test_brief_final_pipeline_completion_is_recognized():
    state = dt.RouterState(
        active_nodes={
            "brief_reporter:0": {
                "agent_name": "brief_reporter",
                "done": True,
            }
        }
    )

    assert dt._has_completed_final_pipeline_node(state) is True


# ── brief→professional 升级：metadata 缓存 + METADATA 注入 ──────────────────


def _brief_upgrade_route() -> dict[str, str]:
    return {
        "request_id": "R1",
        "channel_id": "CH1",
        "session_id": "S1",
        "service_id": "default",
        "agent_id": "default",
    }


def _brief_upgrade_metadata() -> dict[str, Any]:
    return {
        "brief_outline": [{"title": "第一章"}, {"title": "第二章"}],
        "research_intent": "研究新能源汽车市场",
        "language": "zh",
    }


def _seed_brief_upgrade_record(
    route: dict[str, str],
    *,
    report_id: str = "C0",
    metadata: dict[str, Any] | None = None,
    original_query: str = "旧查询",
    original_file_name: str = "旧报告.md",
) -> None:
    dt._BRIEF_UPGRADE_RECORDS[dt._outline_cache_key(route)] = {
        "report_id": report_id,
        "original_query": original_query,
        "original_file_name": original_file_name,
        "metadata": dict(metadata) if metadata is not None else None,
        "upgrade_available": metadata is not None,
    }


def _completed_stream_lines(final_result: dict[str, Any]) -> list[str]:
    """Proven completed-marker stream: reaches the completed branch of _consume_stream."""
    return [
        json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
        json.dumps(
            {
                "agent": "sub_reporter",
                "section_idx": "1",
                "section_total": 2,
                "event": "done",
            }
        ),
        json.dumps(
            {
                "agent": "reporter",
                "section_idx": "0",
                "event": "start",
                "content": "assembling report",
            }
        ),
        json.dumps(
            {
                "agent": "end",
                "section_idx": "0",
                "event": "summary_response",
                "content": json.dumps(final_result),
            }
        ),
        json.dumps(
            {
                "__deepsearch_status__": "completed",
                "conversation_id": "C1",
                "final_result": final_result,
            }
        ),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["wait_feedback", "wait_outline"])
async def test_resumed_brief_can_upgrade_using_its_original_query(tmp_path: Path, phase: str):
    """Exercise execution → real stream completion → next-turn strict upgrade."""
    route = _brief_upgrade_route()
    metadata = _brief_upgrade_metadata()
    proc = _Proc(_completed_stream_lines({"response_content": "# Brief", "metadata": metadata}))
    state = {
        "schema_version": 1, "phase": phase, "query": "原始研究问题",
        "file_name": "原始报告", "conversation_id": "C1", "questions": ["研究范围？"],
        "requested_report_type": "brief", "revision": 1,
    }
    question, answer = ("研究范围？", "中国") if phase == "wait_feedback" else ("大纲审阅", "确认大纲，继续研究")
    route_token = dt.push_deepresearch_route("R1", "CH1", "S1")
    try:
        with ExitStack() as stack:
            for item in _stream_patches(proc, route=route):
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
            stack.enter_context(patch.object(dt, "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "brief.md")})))
            token = de.bind_deepresearch_execution_context(
                tool_call_id="brief-call", state=state, model=None, save_state=lambda _state: None,
                user_input={"status": "answered", "answers": [{"question": question, "selected_options": [answer]}]},
            )
            try:
                result = await de.deepresearch_execute._func(query="恢复调用不应替换原主题")
            finally:
                de.reset_deepresearch_execution_context(token)
        assert result["kind"] == "completed"
        assert result["brief_report"]["upgrade_available"] is True

        token = de.bind_deepresearch_execution_context(
            tool_call_id="upgrade-call", state=None, user_input=None, model=None, save_state=lambda _state: None,
            deepresearch_followup={"v": 1, "action": "upgrade_latest_brief", "source_report_id": "C1"},
        )
        try:
            with patch.object(de, "_call_deepresearch_stream_impl", new=AsyncMock(return_value={
                "status": "completed", "conversation_id": "C2", "report_delivered": True,
            })) as stream:
                upgraded = await de.deepresearch_execute._func(query="生成完整报告")
            assert upgraded["kind"] == "completed", upgraded
            assert stream.await_args.kwargs["query"] == "原始研究问题"
            assert stream.await_args.kwargs["file_name"] == "原始报告完整版"
            assert stream.await_args.kwargs["_upgrade_brief_metadata"] == metadata
        finally:
            de.reset_deepresearch_execution_context(token)
    finally:
        dt.reset_deepresearch_route(route_token)
        dt._BRIEF_UPGRADE_RECORDS.pop(dt._outline_cache_key(route), None)


@pytest.mark.parametrize("query", ["", " \n "])
def test_brief_without_original_query_is_not_advertised_as_upgradeable(query):
    route = _brief_upgrade_route()
    try:
        assert dt._register_brief_upgrade_record(
            route, report_id="C1", original_query=query,
            original_file_name="原报告", metadata=_brief_upgrade_metadata(),
        ) is False
        assert dt._get_brief_upgrade_record(route)["upgrade_available"] is False
    finally:
        dt._BRIEF_UPGRADE_RECORDS.pop(dt._outline_cache_key(route), None)


@pytest.mark.asyncio
async def test_brief_completion_caches_metadata_and_marks_upgrade_available(
    tmp_path: Path,
):
    """brief 完成态 metadata（含 brief_outline）→ 登记可升级记录 + 小描述。"""
    final_result = {
        "response_content": "# Brief",
        "metadata": _brief_upgrade_metadata(),
    }
    proc = _Proc(_completed_stream_lines(final_result))
    route = _brief_upgrade_route()
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(
                    dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()
                )
            )
            stack.enter_context(
                patch.object(
                    dt,
                    "_write_report_artifacts_stream",
                    new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
                )
            )
            outcome = json.loads(
                await dt.deepresearch_stream._func(
                    action="start",
                    query="研究新能源汽车市场",
                    file_name="新能源汽车报告.md",
                    report_type="brief",
                )
            )

        assert outcome == {
            "status": "completed",
            "conversation_id": "C1",
            "report_delivered": True,
            "brief_upgrade_available": True,
            "brief_report": {
                "v": 1,
                "report_id": "C1",
                "report_type": "brief",
                "report_delivered": True,
                "title": "新能源汽车报告",
                "upgrade_available": True,
            },
        }
        assert dt._get_brief_upgrade_record(route) == {
            "report_id": "C1",
            "original_query": "研究新能源汽车市场",
            "original_file_name": "新能源汽车报告.md",
            "metadata": _brief_upgrade_metadata(),
            "upgrade_available": True,
            "report_path": str(tmp_path / "r.md"),
        }
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_refreshed_brief_delivers_new_file_and_replaces_source_cache(tmp_path: Path):
    route = _brief_upgrade_route()
    _seed_brief_upgrade_record(route, report_id="original-brief", metadata=_brief_upgrade_metadata())
    proc = _Proc(_completed_stream_lines({
        "response_content": "<h1>补充后的精简报告</h1>",
        "response_content_type": "text/html",
        "metadata": _brief_upgrade_metadata(),
    }))
    report = tmp_path / "refreshed.html"
    report.write_text("<h1>补充后的精简报告</h1>", encoding="utf-8")
    push = AsyncMock()
    refresh_query = "包含原报告和本次补充要求的合成查询" + "报告证据" * 10_000
    try:
        with ExitStack() as stack:
            mocks = [stack.enter_context(item) for item in _stream_patches(proc, route=route)]
            stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
            stack.enter_context(patch.object(dt, "_write_report_html", new=AsyncMock(
                return_value=str(report),
            )))
            claim = stack.enter_context(patch.object(dt, "_claim_start_snapshot", new=AsyncMock()))
            outcome = json.loads(await dt._call_deepresearch_stream_impl(
                action="start", query=refresh_query,
                file_name="原报告（补充版-abcd1234）", report_type="brief",
                upgrade_from_brief=False, _brief_refresh_original_query="原始研究任务",
            ))
        assert outcome["report_delivered"] is True
        assert outcome["brief_report"]["report_id"] == "C1"
        assert outcome["brief_report"]["report_type"] == "brief"
        assert outcome["brief_report"]["upgrade_available"] is True
        record = dt._get_brief_upgrade_record(route)
        assert record["report_id"] == "C1"
        assert record["original_query"] == "原始研究任务"
        assert record["report_path"] == str(report)
        assert dt._deepresearch_brief_refresh_query_ctx.get() is None
        claim.assert_not_awaited()
        file_pushes = [call.args[0]["payload"] for call in push.send_push.await_args_list
                       if call.args[0]["payload"].get("event_type") == "chat.file"]
        assert len(file_pushes) == 1
        assert file_pushes[0]["files"][0]["path"] == str(report)
        frame = json.loads(bytes(proc.stdin.data))
        assert frame["request_query"] == refresh_query
        assert "REQUEST_QUERY" not in frame["config"]
        argv = mocks[5].await_args.args
        assert argv[argv.index("--query") + 1] == ""
        assert all(refresh_query not in str(value) for value in mocks[5].await_args.kwargs["env"].values())
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_professional_completion_does_not_overwrite_brief_cache(tmp_path: Path):
    """professional 完成不覆写记录、不打标、不带小描述（记录只收 brief 完成态）。"""
    seeded = {"brief_outline": [{"title": "旧大纲"}], "research_intent": "旧意图"}
    route = _brief_upgrade_route()
    _seed_brief_upgrade_record(route, report_id="C0", metadata=seeded)
    final_result = {
        "response_content": "# Professional",
        "metadata": {
            "brief_outline": [{"title": "不应进入缓存"}],
            "research_intent": "不应进入缓存",
        },
    }
    proc = _Proc(_completed_stream_lines(final_result))
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(
                    dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()
                )
            )
            stack.enter_context(
                patch.object(
                    dt,
                    "_write_report_artifacts_stream",
                    new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
                )
            )
            outcome = json.loads(
                await dt.deepresearch_stream._func(
                    action="start", query="q", report_type="professional"
                )
            )

        assert outcome == {
            "status": "completed",
            "conversation_id": "C1",
            "report_delivered": True,
        }
        record = dt._get_brief_upgrade_record(route)
        assert record is not None
        assert record["report_id"] == "C0"
        assert record["metadata"] == seeded
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_brief_completion_without_metadata_neither_caches_nor_flags(
    tmp_path: Path,
):
    """final_result 无 metadata（或无 brief_outline）→ 登记不可用记录、不打标。"""
    final_result = {"response_content": "# Brief"}  # 无 metadata
    proc = _Proc(_completed_stream_lines(final_result))
    route = _brief_upgrade_route()
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(
                    dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()
                )
            )
            stack.enter_context(
                patch.object(
                    dt,
                    "_write_report_artifacts_stream",
                    new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
                )
            )
            outcome = json.loads(
                await dt.deepresearch_stream._func(
                    action="start", query="q", report_type="brief"
                )
            )

        assert outcome == {
            "status": "completed",
            "conversation_id": "C1",
            "report_delivered": True,
            "brief_report": {
                "v": 1,
                "report_id": "C1",
                "report_type": "brief",
                "report_delivered": True,
                "title": "研究报告",
                "upgrade_available": False,
            },
        }
        record = dt._get_brief_upgrade_record(route)
        assert record is not None
        assert record["upgrade_available"] is False
        assert record["metadata"] is None

        # metadata 存在但缺 brief_outline → 同样登记不可用、不打标
        dt._BRIEF_UPGRADE_RECORDS.clear()
        proc2 = _Proc(
            _completed_stream_lines(
                {"response_content": "# Brief", "metadata": {"language": "zh"}}
            )
        )
        patches2 = _stream_patches(proc2, route=route)
        with ExitStack() as stack:
            for item in patches2:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(
                    dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()
                )
            )
            stack.enter_context(
                patch.object(
                    dt,
                    "_write_report_artifacts_stream",
                    new=AsyncMock(return_value={"md": str(tmp_path / "r2.md")}),
                )
            )
            outcome2 = json.loads(
                await dt.deepresearch_stream._func(
                    action="start", query="q", report_type="brief"
                )
            )

        assert "brief_upgrade_available" not in outcome2
        assert outcome2["brief_report"]["upgrade_available"] is False
        record2 = dt._get_brief_upgrade_record(route)
        assert record2 is not None
        assert record2["upgrade_available"] is False
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_upgrade_start_injects_cached_metadata_into_config_frame():
    """升级 start（professional + upgrade_from_brief + 记录可用）→ METADATA 入 config 帧。"""
    route = _brief_upgrade_route()
    metadata = _brief_upgrade_metadata()
    _seed_brief_upgrade_record(route, report_id="C1", metadata=metadata)
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "workflow_error",
                    "error": "done",
                }
            )
        ]
    )
    patches = _stream_patches(proc, route=route)
    try:
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            await dt.deepresearch_stream._func(
                action="start",
                query="q",
                report_type="professional",
                upgrade_from_brief=True,
            )

        frame = json.loads(bytes(proc.stdin.data))
        assert frame["config"]["REPORT_TYPE"] == "professional"
        assert json.loads(frame["config"]["METADATA"]) == metadata
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_upgrade_stream_does_not_claim_same_topic_snapshot():
    route = _brief_upgrade_route()
    _seed_brief_upgrade_record(route, report_id="C1", metadata=_brief_upgrade_metadata())
    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error": "done"})])
    try:
        with ExitStack() as stack:
            for patched in _stream_patches(proc, route=route):
                stack.enter_context(patched)
            claim = stack.enter_context(patch.object(
                dt, "_claim_start_snapshot", new=AsyncMock(return_value={
                    "conversation_id": "old-stopped", "stopped": True, "node": "reporter",
                }),
            ))
            spawn = stack.enter_context(patch(
                "asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc),
            ))
            await dt.deepresearch_stream._func(
                action="start", query="q", report_type="professional", upgrade_from_brief=True,
            )
        claim.assert_not_awaited()
        assert "run" in spawn.await_args.args
        assert "resume" not in spawn.await_args.args
        assert "METADATA" in json.loads(bytes(proc.stdin.data))["config"]
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_upgrade_start_without_cache_degrades_to_plain_professional(caplog):
    """缓存缺失 → 不注入 METADATA，降级普通 professional，留 warning。"""
    route = _brief_upgrade_route()
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "workflow_error",
                    "error": "done",
                }
            )
        ]
    )
    patches = _stream_patches(proc, route=route)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
        with caplog.at_level(
            logging.WARNING,
            logger="jiuwenswarm.agents.harness.common.tools.deepresearch.tools",
        ):
            await dt.deepresearch_stream._func(
                action="start",
                query="q",
                report_type="professional",
                upgrade_from_brief=True,
            )

    frame = json.loads(bytes(proc.stdin.data))
    assert frame["config"]["REPORT_TYPE"] == "professional"
    assert "METADATA" not in frame["config"]
    assert "no usable brief metadata" in caplog.text


@pytest.mark.asyncio
async def test_resume_does_not_inject_metadata_even_with_upgrade_flag():
    """resume 路径不注入 METADATA（SDK checkpoint 续跑，StartNode 不重跑）。"""
    route = _brief_upgrade_route()
    _seed_brief_upgrade_record(route, report_id="C1", metadata=_brief_upgrade_metadata())
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "workflow_error",
                    "error": "done",
                }
            )
        ]
    )
    patches = _stream_patches(proc, route=route)
    try:
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            await dt.deepresearch_stream._func(
                action="resume",
                conversation_id="C1",
                node="feedback_handler",
                feedback="补充研究方向",
                report_type="professional",
                upgrade_from_brief=True,
            )

        frame = json.loads(bytes(proc.stdin.data))
        assert "METADATA" not in frame["config"]
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


def test_register_brief_upgrade_record_rejects_invalid_and_supersedes(caplog):
    """空/缺 brief_outline/超限/report_id 空 → 登记不可用；合法载荷可升级。"""
    route = _brief_upgrade_route()
    try:
        assert (
            dt._register_brief_upgrade_record(
                route,
                report_id="C1",
                original_query="q",
                original_file_name="f.md",
                metadata={},
            )
            is False
        )
        record = dt._get_brief_upgrade_record(route)
        assert record is not None and record["upgrade_available"] is False

        oversize = {
            "brief_outline": [{"title": "x" * 1024}] * 64,  # > 64KiB 序列化
            "research_intent": "i",
            "language": "zh",
        }
        with caplog.at_level(
            logging.WARNING,
            logger="jiuwenswarm.agents.harness.common.tools.deepresearch.tools",
        ):
            assert (
                dt._register_brief_upgrade_record(
                    route,
                    report_id="C1",
                    original_query="q",
                    original_file_name="f.md",
                    metadata=oversize,
                )
                is False
            )
        assert "too large to cache" in caplog.text
        record = dt._get_brief_upgrade_record(route)
        assert record is not None and record["upgrade_available"] is False

        # report_id 空 → 无法作为身份被 strict 校验，登记为不可用
        assert (
            dt._register_brief_upgrade_record(
                route,
                report_id="",
                original_query="q",
                original_file_name="f.md",
                metadata=_brief_upgrade_metadata(),
            )
            is False
        )

        valid = _brief_upgrade_metadata()
        assert (
            dt._register_brief_upgrade_record(
                route,
                report_id="C2",
                original_query="q2",
                original_file_name="f2.md",
                metadata=valid,
            )
            is True
        )
        assert dt._get_brief_upgrade_record(route) == {
            "report_id": "C2",
            "original_query": "q2",
            "original_file_name": "f2.md",
            "metadata": valid,
            "upgrade_available": True,
        }
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_unavailable_brief_supersedes_stale_record_and_degrades_upgrade(
    tmp_path: Path,
):
    """C 完成但缓存失败 → 覆盖 B 的可升级记录；后续手动升级不注入 METADATA。"""
    route = _brief_upgrade_route()
    _seed_brief_upgrade_record(route, report_id="B", metadata=_brief_upgrade_metadata())
    final_result = {"response_content": "# Brief C"}  # 无 metadata
    proc = _Proc(_completed_stream_lines(final_result))
    patches = _stream_patches(proc, route=route)
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(
                patch.object(
                    dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()
                )
            )
            stack.enter_context(
                patch.object(
                    dt,
                    "_write_report_artifacts_stream",
                    new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
                )
            )
            outcome = json.loads(
                await dt.deepresearch_stream._func(
                    action="start", query="qC", report_type="brief"
                )
            )

        assert outcome["brief_report"]["report_id"] == "C1"
        assert outcome["brief_report"]["upgrade_available"] is False
        record = dt._get_brief_upgrade_record(route)
        assert record is not None
        assert record["report_id"] == "C1"
        assert record["upgrade_available"] is False

        # 后续手动升级：无可用记录 → 不注入 METADATA（不回退到 B 的大纲）
        proc2 = _Proc(
            [
                json.dumps(
                    {
                        "__deepsearch_status__": "error",
                        "error_code": "workflow_error",
                        "error": "done",
                    }
                )
            ]
        )
        patches2 = _stream_patches(proc2, route=route)
        with patches2[0], patches2[1], patches2[2], patches2[3], patches2[4], patches2[5]:
            await dt.deepresearch_stream._func(
                action="start",
                query="q",
                report_type="professional",
                upgrade_from_brief=True,
            )
        frame = json.loads(bytes(proc2.stdin.data))
        assert "METADATA" not in frame["config"]
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


@pytest.mark.asyncio
async def test_upgrade_start_prefers_passed_snapshot_over_record():
    """execution.py 传下的已校验快照优先于缓存读取（同源绑定不二次选源）。"""
    route = _brief_upgrade_route()
    _seed_brief_upgrade_record(route, report_id="C1", metadata=_brief_upgrade_metadata())
    snapshot = {"brief_outline": [{"title": "快照大纲"}], "research_intent": "快照意图"}
    proc = _Proc(
        [
            json.dumps(
                {
                    "__deepsearch_status__": "error",
                    "error_code": "workflow_error",
                    "error": "done",
                }
            )
        ]
    )
    patches = _stream_patches(proc, route=route)
    try:
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            await dt._call_deepresearch_stream_impl(
                _upgrade_brief_metadata=snapshot,
                action="start",
                query="q",
                report_type="professional",
                upgrade_from_brief=True,
            )

        frame = json.loads(bytes(proc.stdin.data))
        assert json.loads(frame["config"]["METADATA"]) == snapshot
    finally:
        dt._BRIEF_UPGRADE_RECORDS.clear()


# ── P2 修复：完成结果回传 SDK 最后生效的大纲章节标题 ───────────────────────


def _completion_outline_json(titles: list[str]) -> str:
    return json.dumps(
        {
            "title": "测试报告",
            "sections": [
                {"id": str(index + 1), "title": title}
                for index, title in enumerate(titles)
            ],
        },
        ensure_ascii=False,
    )


def _outline_stream_lines(fragments: list[str]) -> list[str]:
    return [
        json.dumps({"agent": "outline", "content": fragment})
        for fragment in fragments
    ]


async def _run_completed_stream(lines: list[str], tmp_path: Path) -> dict[str, Any]:
    proc = _Proc(lines)
    patches = _stream_patches(proc, route=_brief_upgrade_route())
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(
            patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock())
        )
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        return json.loads(
            await dt.deepresearch_stream._func(
                action="start", query="q", report_type="professional"
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["whole", "fragmented", "incomplete"])
async def test_revised_outline_updates_live_section_titles_after_resume(tmp_path, shape):
    route = _brief_upgrade_route()
    original = {"1": "原销量章节", "2": "原竞争力章节"}
    updated = {"1": "修改后的销量章节", "2": "修改后的竞争力章节"}
    serialized = _completion_outline_json(list(updated.values()))
    fragments = {
        "whole": [serialized],
        "fragmented": [serialized[:45], serialized[45:90], serialized[90:]],
        "incomplete": [serialized[:45]],
    }[shape]
    proc = _Proc(_outline_stream_lines(fragments) + [
        json.dumps({"agent": "plan_reasoning", "event": "start", "section_idx": "1",
                    "section_total": 2, "section_title": original["1"], "content": "开始研究"}),
        json.dumps({"__deepsearch_status__": "error", "error": "test stop"}),
    ])
    push = AsyncMock()
    dt._cache_outline_titles(route, "C1", original)
    try:
        with patch.object(dt, "WebSocketGatewayPushTransport", return_value=push), patch.object(
            dt, "deepresearch_todo_path", return_value=tmp_path / "todo.md"
        ):
            await dt._consume_stream(
                proc=proc, route=route, action="resume", node="outline_interaction",
                query="q", conversation_id="C1", file_name="r", secrets=(), report_type="professional",
            )
        section = next(call.args[0]["payload"] for call in push.send_push.await_args_list
                       if call.args[0]["payload"].get("stream_source_id") == "deepresearch_section_1")
        assert section["task_content"] == (original if shape == "incomplete" else updated)["1"]
    finally:
        dt._clear_outline_title_cache(route, "C1")


@pytest.mark.asyncio
async def test_completed_outcome_carries_outline_sections_from_fragments(tmp_path):
    """分片大纲累积成完整 JSON：completed 结果按 sections 顺序回传顶级章节标题。"""
    titles = ["用户画像", "行为习惯", "真实痛点", "潜在需求与来源", "消费决策逻辑"]
    serialized = _completion_outline_json(titles)
    lines = _outline_stream_lines(
        [serialized[:80], serialized[80:180], serialized[180:]]
    ) + _completed_stream_lines({"response_content": "# Professional"})

    outcome = await _run_completed_stream(lines, tmp_path)

    assert outcome == {
        "status": "completed",
        "conversation_id": "C1",
        "report_delivered": True,
        "outline_sections": titles,
    }


@pytest.mark.asyncio
async def test_completed_outcome_keeps_last_valid_outline_sections(tmp_path):
    """完整大纲之后又收到不完整分片：以最后一份完整有效版本为准。"""
    valid_titles = ["章节A", "章节B"]
    lines = _outline_stream_lines(
        [_completion_outline_json(valid_titles), '{"title": ']
    ) + _completed_stream_lines({"response_content": "# Professional"})

    outcome = await _run_completed_stream(lines, tmp_path)

    assert outcome["outline_sections"] == valid_titles


@pytest.mark.asyncio
async def test_completed_outcome_omits_outline_sections_when_fragments_incomplete(
    tmp_path,
):
    """分片始终拼不成有效大纲：不回传空列表覆盖原值。"""
    lines = _outline_stream_lines(
        ['{"title": "测试报告", ', '"sections": [']
    ) + _completed_stream_lines({"response_content": "# Professional"})

    outcome = await _run_completed_stream(lines, tmp_path)

    assert "outline_sections" not in outcome


@pytest.mark.asyncio
async def test_completed_outcome_omits_outline_sections_without_outline_stream(
    tmp_path,
):
    """直接确认（完成调用内无大纲流）：字段缺失，不覆盖已有章节。"""
    lines = _completed_stream_lines({"response_content": "# Professional"})

    outcome = await _run_completed_stream(lines, tmp_path)

    assert "outline_sections" not in outcome


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["whole", "fragmented", "missing"])
async def test_edit_resume_rejects_unapplied_outline_before_report_delivery(tmp_path, shape):
    route = _outline_route()
    serialized = _completion_outline_json(["架构设计", "部署方案", "性能评估"])
    fragments = {
        "whole": [serialized],
        "fragmented": [serialized[:45], serialized[45:90], serialized[90:]],
        "missing": [],
    }[shape]
    proc = _Proc(_outline_stream_lines(fragments) + _completed_stream_lines({
        "response_content": "# 按旧大纲生成的报告",
    }), running=True)
    delivery = AsyncMock(return_value={"md": str(tmp_path / "wrong.md")})
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=route):
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "_get_cached_outline_json", return_value=_three_section_outline()))
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=tmp_path / "todo.md"))
        stack.enter_context(patch.object(dt, "_write_report_artifacts_stream", new=delivery))
        outcome = json.loads(await dt.deepresearch_stream._func(
            action="resume", conversation_id="C1", node="outline_interaction", report_type="professional",
            interaction_result=_outline_interaction_result(
                "outline_use_edited", custom_input="### P1: 架构设计\n### P2: 部署方案\n### P3: 性能评估与受众群体"
            ),
        ))

    assert outcome["status"] == "error"
    assert outcome["error_code"] == (
        "outline_revision_unverified" if shape == "missing" else "outline_revision_not_applied"
    )
    delivery.assert_not_awaited()
    assert proc.terminated == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("edited", [True, False])
async def test_resume_delivers_matching_revision_or_direct_acceptance(tmp_path, edited):
    route = _outline_route()
    expected = ["架构设计", "部署方案", "性能评估与受众群体"]
    serialized = _completion_outline_json(expected)
    fragments = [serialized[:45], serialized[45:]] if edited else []
    proc = _Proc(_outline_stream_lines(fragments) + _completed_stream_lines({"response_content": "# 报告"}))
    delivery = AsyncMock(return_value={"md": str(tmp_path / "report.md")})
    with ExitStack() as stack:
        for item in _stream_patches(proc, route=route):
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "_get_cached_outline_json", return_value=_three_section_outline()))
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=AsyncMock()))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=tmp_path / "todo.md"))
        stack.enter_context(patch.object(dt, "_write_report_artifacts_stream", new=delivery))
        outcome = json.loads(await dt.deepresearch_stream._func(
            action="resume", conversation_id="C1", node="outline_interaction", report_type="professional",
            interaction_result=_outline_interaction_result(
                "outline_use_edited" if edited else "outline_confirm",
                custom_input="### P1: 架构设计\n### P2: 部署方案\n### P3: 性能评估与受众群体" if edited else None,
            ),
        ))

    assert outcome["status"] == "completed"
    if edited:
        assert outcome["outline_sections"] == expected
    delivery.assert_awaited_once()


@pytest.mark.asyncio
async def test_material_reference_crosses_argv_without_body_or_large_config():
    proc = _Proc([json.dumps({"__deepsearch_status__": "interrupted", "agent": "feedback_handler", "conversation_id": "C1"})])
    reference = {"path": "/private/C1/materials.json", "sha256": "a" * 64, "conversation_id": "C1", "results": []}
    patches = _stream_patches(proc)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as spawn:
        await dt._call_deepresearch_stream_impl(action="start", query="q", conversation_id="C1", _materials_reference=reference)
    args = spawn.await_args.args
    assert args[args.index("--materials-file") + 1] == reference["path"]
    assert args[args.index("--materials-sha256") + 1] == reference["sha256"]
    assert len(proc.stdin.data) < 64 * 1024
    assert 'user_materials' not in proc.stdin.data.decode()
    assert 'materials_file' not in str(dt.deepresearch_stream.card)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["start", "resume"])
async def test_legacy_runner_missing_restarts_skill_only_for_new_research(action):
    """Even the compatibility entry must direct a new task back to Skill step 1."""
    with patch.object(dt, "resolve_python_executable", return_value=Path("/runtime/python")), patch.object(
        dt, "_resolve_run_script", return_value=""
    ), patch("asyncio.create_subprocess_exec", new=AsyncMock()) as spawn:
        result = json.loads(await dt.deepresearch_stream._func(
            action=action, query="程序员的 AI 发展方向", file_name="研究报告",
            conversation_id="existing" if action == "resume" else "",
        ))
    assert result["error_code"] == "runner_missing"
    assert result["error"] == "run_deepsearch.py not found"
    spawn.assert_not_awaited()
    if action == "start":
        assert result["fallback"]["mode"] == "model_research"
        assert result["fallback"]["restart_from"] == "明确问题与范围"
        assert result["fallback"]["query"] == "程序员的 AI 发展方向"
    else:
        assert "fallback" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("followup_mode", ["none", "upgrade", "refresh"])
async def test_native_mcp_is_transmitted_only_in_stdin_and_context_is_reset(followup_mode):
    from contextlib import asynccontextmanager
    from jiuwenswarm.agents.harness.common.tools.deepresearch import mcp_search
    source = {"server_name": "search", "server_url": "https://mcp.tavily.com/mcp/",
              "transport_type": "streamable_http", "headers": {"Authorization": "remote-secret"},
              "timeout": 30.0, "type": "search"}
    native = {**source, "server_url": "http://127.0.0.1:34567/mcp",
              "headers": {"Authorization": "gateway-secret"}}

    @asynccontextmanager
    async def gateway(servers):
        assert servers == [source]
        yield [native]

    proc = _Proc([json.dumps({"__deepsearch_status__": "error", "error_code": "test_stop"})])
    patches = _stream_patches(proc)
    private_kwargs = {}
    if followup_mode == "upgrade":
        private_kwargs = {"_upgrade_brief_metadata": _brief_upgrade_metadata(),
                          "upgrade_from_brief": True, "report_type": "professional"}
    elif followup_mode == "refresh":
        private_kwargs = {"_brief_refresh_original_query": "original topic", "report_type": "brief"}
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5] as spawn:
        with patch.object(mcp_search, "search_mcp_gateway", gateway):
            await dt._call_deepresearch_stream_impl(action="start", query="q", _mcp_servers=[source], **private_kwargs)
    frame = json.loads(proc.stdin.data)
    assert frame["version"] == 1
    assert json.loads(frame["config"]["MCP_SERVERS_JSON"]) == [native]
    assert "remote-secret" not in repr(frame)
    assert "gateway-secret" not in repr(spawn.await_args)
    assert "127.0.0.1" in spawn.await_args.kwargs["env"]["NO_PROXY"]
    if followup_mode == "upgrade":
        assert json.loads(frame["config"]["METADATA"]) == _brief_upgrade_metadata()
        assert frame["config"]["REPORT_TYPE"] == "professional"
    elif followup_mode == "refresh":
        assert frame["request_query"] == "q"
        argv = spawn.await_args.args
        assert argv[argv.index("--query") + 1] == ""
        assert frame["config"]["REPORT_TYPE"] == "brief"
    assert dt._mcp_servers_ctx.get() is None
    assert dt._deepresearch_upgrade_snapshot_ctx.get() is None
    assert dt._deepresearch_brief_refresh_query_ctx.get() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("content_type,extension", [("text/markdown", "md"), ("text/html", "html")])
async def test_main_agent_plan_keeps_progress_without_overwriting_todos(tmp_path: Path, content_type: str, extension: str):
    proc = _Proc(
        [
            json.dumps({"__deepsearch_status__": "started", "conversation_id": "C1"}),
            json.dumps({"agent": "outline", "content": "# 1. Scope"}),
            json.dumps(
                {
                    "agent": "sub_reporter",
                    "section_idx": "1",
                    "section_total": 1,
                    "event": "summary_response",
                    "content": "SUCCESS",
                }
            ),
            json.dumps(
                {
                    "__deepsearch_status__": "completed",
                    "conversation_id": "C1",
                    "final_result": {
                        "response_content": "final",
                        "response_content_type": content_type,
                        "response_markdown": "# SDK report\n\nMarkdown body.",
                    },
                }
            ),
        ]
    )
    route = {
        "request_id": "R",
        "channel_id": "CH",
        "session_id": "S",
        "service_id": "default",
        "agent_id": "default",
    }
    push = AsyncMock()
    persist = Mock(return_value=True)
    patches = _stream_patches(proc, route=route)
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "deepresearch_todo_path", return_value=tmp_path / "todo.json"))
        stack.enter_context(patch.object(dt, "persist_deepresearch_task_update", persist))
        stack.enter_context(
            patch.object(
                dt,
                "_write_report_artifacts_stream",
                new=AsyncMock(return_value={"md": str(tmp_path / "r.md")}),
            )
        )
        stack.enter_context(patch.object(dt, "_write_report_html", new=AsyncMock(return_value=str(tmp_path / "r.html"))))
        stack.enter_context(patch.object(dt, "_get_effective_request_output_dir", return_value=tmp_path))
        scope_token = dt._deepresearch_process_scope_ctx.set(("todo:research", "call-1"))
        token = dt._deepresearch_main_agent_plan_ctx.set(True)
        try:
            outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
        finally:
            dt._deepresearch_main_agent_plan_ctx.reset(token)
            dt._deepresearch_process_scope_ctx.reset(scope_token)
    assert outcome["status"] == "completed"
    payloads = [call.args[0]["payload"] for call in push.send_push.await_args_list]
    assert not any(item.get("event_type") == "task.update" for item in payloads)
    assert any(item.get("event_type") == "task.start" for item in payloads)
    assert any(item.get("event_type") == "task.complete" for item in payloads)
    process = [item for item in payloads if item.get("event_type") in {"task.start", "task.complete", "chat.reasoning"}]
    assert process
    assert all(item["task_id"] == "todo:research" for item in process)
    assert all(item["stream_source_id"].startswith("deepresearch:call-1:") for item in process)
    assert not any(item.get("event_type") == "chat.file" for item in payloads)
    primary, *companions = outcome["report_files"]
    assert primary == {"path": str(tmp_path / f"r.{extension}"), "name": f"r.{extension}", "mime_type": content_type}
    if content_type == "text/html":
        companion, = companions
        assert companion["mime_type"] == "text/markdown"
        assert Path(companion["path"]).read_text(encoding="utf-8").strip() == "# SDK report\n\nMarkdown body."
    else:
        assert companions == []
    assert outcome["report_prepared"] is True
    assert outcome["report_delivered"] is False
    persist.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["completed", "error"])
async def test_unbound_main_agent_closes_outline_and_stages_across_resume(tmp_path, terminal):
    route = _race_route()
    push = AsyncMock()
    persist = AsyncMock()
    outline = [
        {"__deepsearch_status__": "started", "conversation_id": "C1"},
        {"agent": "outline", "event": "start"},
        {"agent": "outline", "event": "message", "content": "# 1. Scope"},
        {"agent": "outline", "event": "done"},
        {"__deepsearch_status__": "interrupted", "agent": "outline_interaction", "conversation_id": "C1"},
    ]
    resume = [
        {"__deepsearch_status__": "resuming", "conversation_id": "C1"},
        {"agent": "outline_interaction", "event": "user_input_ended"},
        {"agent": "sub_reporter", "section_idx": "1", "section_total": 1,
         "event": "summary_response", "content": "SUCCESS"},
        {"__deepsearch_status__": terminal, "conversation_id": "C1", "error_code": "sdk_failed",
         "final_result": {"response_content": "<html>report</html>", "response_content_type": "text/html"}},
    ]
    with ExitStack() as stack:
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "persist_deepresearch_task_update", persist))
        stack.enter_context(patch.object(dt, "_locate_salvage_report", return_value=None))
        stack.enter_context(patch.object(dt, "_write_native_html_artifacts", new=AsyncMock(
            return_value={"html": str(tmp_path / "report.html")},
        )))
        token = dt._deepresearch_main_agent_plan_ctx.set(True)
        stack.callback(dt._deepresearch_main_agent_plan_ctx.reset, token)
        outcome = await dt._consume_stream(
            proc=_Proc([json.dumps(chunk) for chunk in outline]), route=route, action="start", node="",
            query="q", conversation_id="C1", file_name="report", secrets=(), report_type="professional",
            todo_context=(tmp_path / "todo.json", object()),
        )
        assert outcome["status"] == "interrupted"
        token = dt._deepresearch_router_state_ctx.set(outcome["_router_state"])
        stack.callback(dt._deepresearch_router_state_ctx.reset, token)
        outcome = await dt._consume_stream(
            proc=_Proc([json.dumps(chunk) for chunk in resume]),
            route={**route, "request_id": "R-resume"}, action="resume", node="outline_interaction",
            query="q", conversation_id="C1", file_name="report", secrets=(), report_type="professional",
            todo_context=(tmp_path / "todo.json", object()),
        )

    frames = [call.args[0] for call in push.send_push.await_args_list]
    payloads = [frame["payload"] for frame in frames]
    assert [
        (frame["request_id"], frame["payload"]["event_type"], frame["payload"]["task_id"])
        for frame in frames
        if frame["payload"].get("stream_source_id") == "dr_outline"
        and frame["payload"]["event_type"] in {"task.start", "task.complete"}
    ] == [(route["request_id"], "task.start", "deepresearch_stage_2"),
          (route["request_id"], "task.complete", "deepresearch_stage_2")]
    snapshots = [frame for frame in frames if frame["payload"]["event_type"] == "task.update"]
    assert snapshots[0]["request_id"] == route["request_id"]
    assert all(frame["payload"].get("source") == "deepresearch_main_agent" for frame in snapshots)
    assert any(frame["payload"]["tasks"][1]["status"] == "in_progress" for frame in snapshots)
    final_snapshots = [frame for frame in snapshots
                       if all(task["status"] == "completed" for task in frame["payload"]["tasks"])]
    assert outcome["status"] == terminal
    if terminal == "completed":
        assert final_snapshots == [snapshots[-1]]
        assert snapshots[-1]["request_id"] == "R-resume"
        assert outcome["report_prepared"] is True
        assert outcome["report_delivered"] is False
    else:
        assert final_snapshots == []
        assert outcome["error_code"] == "sdk_failed"
    assert not any(payload["event_type"] == "chat.file" for payload in payloads)
    persist.assert_not_awaited()


@pytest.mark.parametrize("node", ["dr_outline", "deepresearch_section_1", "deepresearch_final_report"])
def test_main_agent_process_frames_share_explicit_owner_and_lifecycle_identity(node):
    token = dt._deepresearch_process_scope_ctx.set(("todo:research", "workflow-1"))
    try:
        frames = []
        for event in ("task.start", "chat.reasoning", "task.complete"):
            payload = {"event_type": event, "task_id": "deepresearch_stage_3",
                       "stream_source_id": node, "task_content": "检索资料 - 检索并评估全报告证据"}
            original = dict(payload)
            scoped = dt._scope_main_agent_process(payload)
            assert payload == original
            assert scoped["task_id"] == "todo:research"
            assert scoped["skill_call_id"] == "workflow-1"
            assert scoped["skill_node_id"] == node
            assert scoped["source_chunk_type"] == "process"
            assert scoped["task_content"] == "检索资料"
            frames.append(scoped)
        assert len({item["stream_source_id"] for item in frames}) == 1
        assert dt._scope_main_agent_process({"event_type": "chat.file", "files": []}) == {"event_type": "chat.file", "files": []}
    finally:
        dt._deepresearch_process_scope_ctx.reset(token)
    assert dt._scope_main_agent_process(original) == original


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["salvage", "race"])
async def test_main_agent_recovery_prepares_files_without_frontend_delivery(path, tmp_path):
    send = AsyncMock(return_value=True)
    push = AsyncMock()
    token = dt._deepresearch_main_agent_plan_ctx.set(True)
    try:
        with patch.object(dt, "_get_effective_request_output_dir", return_value=tmp_path), \
             patch.object(dt, "WebSocketGatewayPushTransport", return_value=push), \
             patch.object(dt, "_locate_salvage_report", return_value={"response_content": "body", "citation_artifacts": {}}), \
             patch.object(dt, "_write_report_artifacts_stream", new=AsyncMock(return_value=({"md": "/out/report.md"}, None, None, None))), \
             patch.object(dt, "_write_report_html", new=AsyncMock(return_value="/out/report.html")):
            if path == "salvage":
                outcome = await dt._deliver_salvaged_report(route=_race_route(), conversation_id="C1", file_name="report", send=send, reason="test")
            else:
                outcome = await dt._deliver_race_completed_report(
                    chunk={"__deepsearch_status__": "completed", "conversation_id": "C1", "final_result": {"response_content": "<html>report</html>", "response_content_type": "text/html", "response_markdown": "# SDK report"}},
                    route=_race_route(), conversation_id="C1", file_name="report", secrets=())
    finally:
        dt._deepresearch_main_agent_plan_ctx.reset(token)
    assert outcome["report_prepared"] is True
    assert outcome["report_delivered"] is False
    files = outcome["report_files"]
    assert [file["mime_type"] for file in files] == (
        ["text/html", "text/markdown"] if path == "race" else ["text/markdown"]
    )
    if path == "race":
        assert Path(files[1]["path"]).read_text(encoding="utf-8").strip() == "# SDK report"
    assert not any(c.args[0].get("event_type") == "chat.file" for c in send.await_args_list)
    assert not any(c.args[0]["payload"].get("event_type") == "chat.file" for c in push.send_push.await_args_list)
    if path == "race":
        snapshots = [c.args[0]["payload"] for c in push.send_push.await_args_list
                     if c.args[0]["payload"]["event_type"] == "task.update"]
        assert [snapshot["completed_tasks"] for snapshot in snapshots] == [4]
        assert snapshots[0]["source"] == "deepresearch_main_agent"


@pytest.mark.asyncio
async def test_race_does_not_mark_stages_complete_if_report_preparation_fails():
    push = AsyncMock()
    with ExitStack() as stack:
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "_write_native_html_artifacts", new=AsyncMock(side_effect=OSError)))
        token = dt._deepresearch_main_agent_plan_ctx.set(True)
        stack.callback(dt._deepresearch_main_agent_plan_ctx.reset, token)
        outcome = await dt._deliver_race_completed_report(
            chunk={"__deepsearch_status__": "completed", "conversation_id": "C1", "final_result": {
                "response_content": "<html>report</html>", "response_content_type": "text/html",
            }},
            route=_race_route(), conversation_id="C1", file_name="report", secrets=(),
            todo_context=(None, None),
        )

    assert outcome is None
    assert not any(call.args[0]["payload"]["event_type"] == "task.update"
                   for call in push.send_push.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["stream", "race"])
async def test_main_agent_keeps_native_html_when_companion_write_fails(path, tmp_path, caplog):
    route = _race_route()
    native_html = "<!doctype html><html><body>Brief</body></html>"
    final_result = {
        "response_content": native_html,
        "response_content_type": "text/html",
        "response_markdown": "# SDK report",
    }
    private_detail = "private-companion-write-detail"
    push = AsyncMock()
    with ExitStack() as stack:
        stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
        stack.enter_context(patch.object(dt, "_get_effective_request_output_dir", return_value=tmp_path))
        write_markdown = stack.enter_context(
            patch.object(dt, "_write_report_markdown", side_effect=PermissionError(private_detail))
        )
        token = dt._deepresearch_main_agent_plan_ctx.set(True)
        stack.callback(dt._deepresearch_main_agent_plan_ctx.reset, token)
        if path == "stream":
            proc = _Proc(_completed_stream_lines(final_result))
            for item in _stream_patches(proc, route=route):
                stack.enter_context(item)
            outcome = json.loads(await dt.deepresearch_stream._func(action="start", query="q"))
        else:
            outcome = await dt._deliver_race_completed_report(
                chunk={"__deepsearch_status__": "completed", "conversation_id": "C1", "final_result": final_result},
                route=route, conversation_id="C1", file_name="report", secrets=(),
            )

    write_markdown.assert_called_once()
    assert outcome["status"] == "completed"
    assert outcome["report_prepared"] is True
    assert outcome["report_delivered"] is False
    html_file, = outcome["report_files"]
    assert html_file["mime_type"] == "text/html"
    assert Path(html_file["path"]).read_text(encoding="utf-8") == native_html
    assert not any(c.args[0]["payload"].get("event_type") == "chat.file" for c in push.send_push.await_args_list)
    assert "PermissionError" in caplog.text
    assert private_detail not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["primary_write", "cancelled"])
async def test_native_html_artifacts_propagate_primary_failures_and_cancellation(failure, tmp_path):
    final_result = {"response_content": "<html>Brief</html>", "response_markdown": "# Brief"}
    error = OSError if failure == "primary_write" else asyncio.CancelledError
    write_html = AsyncMock(side_effect=error) if failure == "primary_write" else AsyncMock(
        return_value=str(tmp_path / "r.html")
    )
    token = dt._deepresearch_main_agent_plan_ctx.set(True)
    try:
        with patch.object(dt, "_write_report_html", write_html), \
             patch.object(dt, "_write_report_markdown", side_effect=asyncio.CancelledError) as write_markdown:
            with pytest.raises(error):
                await dt._write_native_html_artifacts(final_result, "report", "C1")
            assert write_markdown.call_count == (0 if failure == "primary_write" else 1)
    finally:
        dt._deepresearch_main_agent_plan_ctx.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("main_agent,send_ok", [(True, False), (False, False), (False, True)])
async def test_report_file_delivery_ownership(main_agent, send_ok):
    payload = {"event_type": "chat.file", "files": [{"path": "/out/report.html"}]}
    send = AsyncMock(return_value=send_ok)
    token = dt._deepresearch_main_agent_plan_ctx.set(main_agent)
    try:
        result = await dt._publish_report_files(payload, send)
    finally:
        dt._deepresearch_main_agent_plan_ctx.reset(token)
    assert result is (main_agent or send_ok)
    if main_agent:
        send.assert_not_awaited()
    else:
        send.assert_awaited_once_with(payload)


@pytest.mark.asyncio
async def test_main_agent_brief_caches_source_without_claiming_frontend_delivery(tmp_path):
    route = _brief_upgrade_route()
    proc = _Proc(_completed_stream_lines({
        "response_content": "# Brief", "metadata": _brief_upgrade_metadata(),
    }))
    push = AsyncMock()
    token = dt._deepresearch_main_agent_plan_ctx.set(True)
    try:
        with ExitStack() as stack:
            for item in _stream_patches(proc, route=route):
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "WebSocketGatewayPushTransport", return_value=push))
            stack.enter_context(patch.object(dt, "_write_report_artifacts_stream", new=AsyncMock(
                return_value={"md": str(tmp_path / "r.md")},
            )))
            outcome = json.loads(await dt.deepresearch_stream._func(
                action="start", query="研究新能源汽车", report_type="brief",
            ))
        assert outcome["report_prepared"] is True
        assert outcome["report_delivered"] is False
        assert "brief_report" not in outcome
        assert outcome["brief_upgrade_available"] is True
        assert dt._get_brief_upgrade_record(route)["report_path"] == str(tmp_path / "r.md")
        assert not any(c.args[0]["payload"].get("event_type") == "chat.file" for c in push.send_push.await_args_list)
    finally:
        dt._deepresearch_main_agent_plan_ctx.reset(token)
        dt._BRIEF_UPGRADE_RECORDS.pop(dt._outline_cache_key(route), None)


def test_request_config_uses_service_log_root_for_deepresearch_sdk(tmp_path):
    service_logs = tmp_path / "service-logs"
    with patch.object(dt, "get_logs_dir", return_value=service_logs, create=True) as logs_dir, \
         patch.object(dt, "_build_deepresearch_config", return_value=_valid_config()), \
         patch.object(dt, "get_task_env_overlay", return_value={}), \
         patch.object(dt, "_get_route", return_value={"session_id": "host-session"}):
        config = dt._build_deepresearch_request_config(
            interactive_ask=True, service_id="research-service", agent_id="office",
        )

    assert config["OFFICE_CLAW_DEEPRESEARCH_LOG_DIR"] == str(
        service_logs / "DeepResearch" / "output" / "logs"
    )
    logs_dir.assert_called_once_with("research-service")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["service_root", "fallback_root", "prepare"])
async def test_stream_continues_when_diagnostics_setup_fails(failure, tmp_path, monkeypatch, caplog):
    proc = _Proc()
    patches = _stream_patches(proc)
    monkeypatch.delenv("OFFICEACE_USER_DATA_ROOT", raising=False)
    monkeypatch.delenv("OFFICE_CLAW_HOST_HOME", raising=False)
    monkeypatch.setenv("OFFICE_CLAW_DATA_DIR", "~missing-deepresearch-test-user/data")
    with ExitStack() as stack:
        for index, item in enumerate(patches):
            if index != 2:
                stack.enter_context(item)
        if failure == "service_root":
            stack.enter_context(patch.object(dt, "get_logs_dir", side_effect=KeyError("private detail")))
        else:
            stack.enter_context(patch.object(dt, "get_logs_dir", return_value=tmp_path))
        if failure == "fallback_root":
            stack.enter_context(patch.object(dt, "trusted_fallback_log_config", side_effect=TypeError("private detail")))
        if failure == "prepare":
            stack.enter_context(patch.object(
                dt, "prepare_runner_diagnostics", side_effect=RuntimeError("private detail"),
            ))
        stack.enter_context(patch.object(dt, "_build_deepresearch_config", return_value=_valid_config()))
        stack.enter_context(patch.object(dt, "get_task_env_overlay", return_value={}))
        stack.enter_context(patch.object(dt, "_consume_stream", AsyncMock(return_value={"status": "completed"})))
        result = json.loads(await dt.deepresearch_stream._func(
            action="resume", conversation_id="C-log", node="feedback_handler", feedback="continue",
        ))

    assert result["status"] == "completed"
    assert "日志" in caplog.text or "诊断" in caplog.text
    assert "private detail" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["error", "completed", "interrupted", "stopped"])
async def test_stream_preserves_complete_stderr_in_unique_attempt_logs(status, tmp_path, caplog):
    sdk_logs = tmp_path / "service-logs" / "DeepResearch" / "output" / "logs"
    original_stderr = b"FIRST_CAUSE: invalid outline tool arguments\n" + b"x" * 30_000 + b"\nLAST_EVENT\xff"
    caplog.set_level(logging.INFO)
    for _attempt in range(2):
        proc = _Proc(stderr=original_stderr)
        patches = list(_stream_patches(proc, route={
            "service_id": "research-service", "session_id": "host-session", "request_id": "request-1",
        }))
        patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config(
            OFFICE_CLAW_DEEPRESEARCH_LOG_DIR=str(sdk_logs),
        ))
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "_consume_stream", AsyncMock(return_value={
                "status": status, "conversation_id": "C-log", "node_id": "feedback_handler",
            })))
            spawn = stack.enter_context(patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)))
            result = json.loads(await dt.deepresearch_stream._func(
                action="resume", conversation_id="C-log", node="feedback_handler", feedback="continue",
            ))
        assert result["status"] == status
        assert not any("log_path" in key for key in result)

    journal_files = sorted((sdk_logs.parent.parent / "runner").glob("C-log.*.stderr.log"))
    assert len(journal_files) == 2
    assert journal_files[0].read_bytes() == original_stderr
    assert journal_files[1].read_bytes() == original_stderr
    assert spawn.await_args.kwargs["cwd"] == str(sdk_logs.parent.parent)
    assert "C-log" in caplog.text and "request-1" in caplog.text
    assert str(journal_files[0]) in caplog.text
    assert "FIRST_CAUSE" not in caplog.text


@pytest.mark.asyncio
async def test_cancelled_stream_preserves_stderr_before_reraising(tmp_path):
    sdk_logs = tmp_path / "service-logs" / "DeepResearch" / "output" / "logs"
    proc = _CancellationProc()
    original_stderr = b"FIRST_CAUSE before cancellation\n" + b"g" * 30_000
    stderr_written = asyncio.Event()

    class Reader(_Reader):
        async def read(self, size: int = -1) -> bytes:
            if self.reads:
                # 首块 stderr 写完后，排空任务才会读取下一块。
                stderr_written.set()
            return await super().read(size)

    proc.stderr = Reader(original_stderr)
    manager = Mock()
    patches = list(_stream_patches(proc))
    patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config(
        OFFICE_CLAW_DEEPRESEARCH_LOG_DIR=str(sdk_logs),
    ))

    async def invoke():
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=manager))
            await dt.deepresearch_stream._func(
                action="resume", conversation_id="C-cancel-log", node="stopped",
            )

    task = asyncio.create_task(invoke())
    try:
        await asyncio.wait_for(stderr_written.wait(), timeout=5)
    finally:
        task.cancel()
        proc.release_wait.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert proc.waited >= 1
    assert proc.returncode is not None
    journal_files = list((sdk_logs.parent.parent / "runner").glob("C-cancel-log.*.stderr.log"))
    assert len(journal_files) == 1
    assert journal_files[0].read_bytes() == original_stderr
    manager.untrack_process.assert_called_once()


@pytest.mark.asyncio
async def test_real_runner_process_logs_first_cause_and_binary_tail_under_unicode_path(tmp_path):
    sdk_logs = tmp_path / "位置 with spaces" / "DeepResearch" / "output" / "logs"
    runner = tmp_path / "runner fixture.py"
    runner.write_text(
        "import json, os, sys\n"
        "frame = json.loads(sys.stdin.buffer.readline())\n"
        "cid = sys.argv[sys.argv.index('--conversation-id') + 1]\n"
        "print(json.dumps({'__deepsearch_status__': 'started', 'conversation_id': cid}), flush=True)\n"
        "payload = b'FIRST_CAUSE: invalid outline arguments\\n' + "
        "('\u4e2d\u6587 log\\n' * 6000).encode('utf-8') + b'FINAL_EVENT\\xff'\n"
        "sys.stderr.buffer.write(payload)\n"
        "sys.stderr.buffer.flush()\n"
        "print(json.dumps({'__deepsearch_status__': 'error', 'conversation_id': cid, "
        "'error_code': '211800', 'error': 'workflow failed'}), flush=True)\n",
        encoding="utf-8",
    )
    expected = (
        b"FIRST_CAUSE: invalid outline arguments\n"
        + ("中文 log\n" * 6000).encode("utf-8")
        + b"FINAL_EVENT\xff"
    )
    patches = list(_stream_patches(_Proc()))
    patches[0] = patch.object(dt, "resolve_python_executable", return_value=Path(sys.executable))
    patches[1] = patch.object(dt, "_resolve_run_script", return_value=str(runner))
    patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config(
        OFFICE_CLAW_DEEPRESEARCH_LOG_DIR=str(sdk_logs),
    ))
    with ExitStack() as stack:
        for index, item in enumerate(patches):
            if index != 5:  # The actual Python subprocess and pipes are the subject.
                stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_deepresearch_manager", return_value=Mock()))
        stack.enter_context(patch.object(dt, "_deliver_salvaged_report", AsyncMock(return_value=None)))
        results = await asyncio.wait_for(asyncio.gather(*(
            dt.deepresearch_stream._func(action="start", query="q", conversation_id="C-real-1" if index else "")
            for index in range(2)
        )), timeout=10)

    files = list((sdk_logs.parent.parent / "runner").glob("*.stderr.log"))
    assert len(files) == 2
    assert all(path.read_bytes() == expected for path in files)
    for raw in results:
        outcome = json.loads(raw)
        assert outcome["error_code"] == "211800"
        assert "FIRST_CAUSE" not in outcome["stderr_tail"]
        assert "FINAL_EVENT" in outcome["stderr_tail"]
        assert len(outcome["stderr_tail"]) <= dt.DEEPRESEARCH_STDERR_OUTCOME_MAX_CHARS
        assert "stderr_log_path" not in outcome
        assert any(path.name.startswith(outcome["conversation_id"] + ".") for path in files)


@pytest.mark.asyncio
async def test_cancelled_spawn_closes_journal_and_removes_progress_artifact(tmp_path, caplog):
    sdk_logs = tmp_path / "service-logs" / "DeepResearch" / "output" / "logs"
    entered = asyncio.Event()
    proc = _Proc()
    artifacts = []
    create_artifact = dt._create_progress_artifact

    def record_artifact():
        artifact = create_artifact()
        artifacts.append(artifact)
        return artifact

    async def wait_in_spawn(*_args, **_kwargs):
        entered.set()
        await asyncio.Event().wait()

    patches = list(_stream_patches(proc))
    patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config(
        OFFICE_CLAW_DEEPRESEARCH_LOG_DIR=str(sdk_logs),
    ))
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch("asyncio.create_subprocess_exec", wait_in_spawn))
        progress = stack.enter_context(patch.object(dt, "_create_progress_artifact", side_effect=record_artifact))
        task = asyncio.create_task(dt.deepresearch_stream._func(
            action="resume", conversation_id="C-spawn-cancel", node="stopped",
        ))
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=3)

    files = list((sdk_logs.parent.parent / "runner").glob("C-spawn-cancel.*.stderr.log"))
    assert len(files) == 1
    assert files[0].read_bytes() == b""
    # This also checks Windows closes the file handle before cancellation returns.
    renamed = files[0].with_name("closed.stderr.log")
    files[0].rename(renamed)
    assert renamed.exists()
    assert progress.call_count == 1
    assert not artifacts[0].path.exists()
    assert "spawn_cancelled" in caplog.text
    assert proc.terminated == 0 and proc.killed == 0


@pytest.mark.asyncio
async def test_cancelled_spawn_does_not_wait_indefinitely_for_slow_journal_close(tmp_path):
    from jiuwenswarm.agents.harness.common.tools.deepresearch import diagnostics as dd

    sdk_logs = tmp_path / "service-logs" / "DeepResearch" / "output" / "logs"
    entered, release_close, closed = asyncio.Event(), threading.Event(), threading.Event()
    original_close = dd.RunnerDiagnostics.close

    async def wait_in_spawn(*_args, **_kwargs):
        entered.set()
        await asyncio.Event().wait()

    def slow_close(capture):
        release_close.wait(timeout=5)
        original_close(capture)
        closed.set()

    patches = list(_stream_patches(_Proc()))
    patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config(
        OFFICE_CLAW_DEEPRESEARCH_LOG_DIR=str(sdk_logs),
    ))
    try:
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch("asyncio.create_subprocess_exec", wait_in_spawn))
            stack.enter_context(patch.object(dd.RunnerDiagnostics, "close", slow_close))
            stack.enter_context(patch.object(dd, "_CLOSE_TIMEOUT_SECONDS", 0.03))
            task = asyncio.create_task(dt.deepresearch_stream._func(
                action="resume", conversation_id="C-slow-close", node="stopped",
            ))
            await asyncio.wait_for(entered.wait(), timeout=5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=1)
            assert dd._CLOSE_TASKS  # Retained until the disk worker finishes.
            release_close.set()
            assert await asyncio.wait_for(asyncio.to_thread(closed.wait, 2), timeout=3)
            await asyncio.sleep(0)
    finally:
        release_close.set()

    files = list((sdk_logs.parent.parent / "runner").glob("C-slow-close.*.stderr.log"))
    assert len(files) == 1
    files[0].rename(files[0].with_name("closed.stderr.log"))


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["prepare", "write", "read"])
async def test_journal_failure_keeps_research_and_pipe_drain_alive(failure, tmp_path, caplog):
    from jiuwenswarm.agents.harness.common.tools.deepresearch import diagnostics as dd

    root = tmp_path / "service-logs"
    if failure == "prepare":
        root.write_text("preserve this file", encoding="utf-8")
    sdk_logs = root / "DeepResearch" / "output" / "logs"

    class Chunks:
        reads = 0

        async def read(self, _size):
            self.reads += 1
            if self.reads == 2 and failure == "read":
                raise OSError("private device detail")
            return {1: b"FIRST_CAUSE\n", 2: b"LAST_EVENT\n"}.get(self.reads, b"")

    reader = Chunks()
    proc = _Proc()
    proc.stderr = reader
    fdopen = dd.os.fdopen

    class FailedDisk:
        def __init__(self, stream):
            self.stream = stream

        def write(self, _chunk):
            raise OSError("private device detail")

        def flush(self):
            self.stream.flush()

        def close(self):
            self.stream.close()

    patches = list(_stream_patches(proc))
    patches[2] = patch.object(dt, "_build_deepresearch_request_config", return_value=_valid_config(
        OFFICE_CLAW_DEEPRESEARCH_LOG_DIR=str(sdk_logs),
    ))
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        if failure == "write":
            stack.enter_context(patch.object(dd.os, "fdopen", side_effect=lambda *a, **kw: FailedDisk(fdopen(*a, **kw))))
        stack.enter_context(patch.object(dt, "_consume_stream", AsyncMock(return_value={"status": "completed"})))
        spawn = stack.enter_context(patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)))
        result = json.loads(await asyncio.wait_for(dt.deepresearch_stream._func(
            action="resume", conversation_id="C-disk-failure", node="stopped",
        ), timeout=5))
    assert result["status"] == "completed"
    assert reader.reads == (2 if failure == "read" else 3)
    assert "private device detail" not in caplog.text
    if failure == "prepare":
        assert "cwd" not in spawn.await_args.kwargs
        assert "诊断准备失败" in caplog.text
        assert root.read_text(encoding="utf-8") == "preserve this file"
    elif failure == "write":
        assert "日志写入失败" in caplog.text
    else:
        assert "stderr_read_OSError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("root_key", ["OFFICEACE_USER_DATA_ROOT", "OFFICE_CLAW_DATA_DIR", "OFFICE_CLAW_HOST_HOME", None])
async def test_runner_fallback_root_crosses_only_config_frame_from_trusted_process_env(root_key, tmp_path, monkeypatch):
    process_root = tmp_path / "可信 user data"
    for key in ["OFFICEACE_USER_DATA_ROOT", "OFFICE_CLAW_DATA_DIR", "OFFICE_CLAW_HOST_HOME"]:
        monkeypatch.delenv(key, raising=False)
    if root_key:
        monkeypatch.setenv(root_key, str(process_root))
    proc = _Proc()
    patches = list(_stream_patches(proc))
    patches[2] = patch.object(dt, "_build_deepresearch_config", return_value=_valid_config())
    with ExitStack() as stack:
        for item in patches:
            stack.enter_context(item)
        stack.enter_context(patch.object(dt, "get_task_env_overlay", return_value={
            "OFFICEACE_USER_DATA_ROOT": "/untrusted/tenant/path",
            "OFFICE_CLAW_DATA_DIR": "/untrusted/tenant/path",
        }))
        stack.enter_context(patch.object(dt, "get_logs_dir", return_value=tmp_path / "service-logs"))
        stack.enter_context(patch.object(dt, "_consume_stream", AsyncMock(return_value={"status": "completed"})))
        spawn = stack.enter_context(patch("asyncio.create_subprocess_exec", AsyncMock(return_value=proc)))
        await dt.deepresearch_stream._func(action="start", query="q", conversation_id="C-frame-root")

    config = json.loads(proc.stdin.data)["config"]
    if root_key == "OFFICE_CLAW_HOST_HOME":
        assert config["OFFICE_CLAW_DATA_DIR"] == str(process_root / ".office-claw")
    elif root_key:
        assert config[root_key] == str(process_root)
    else:
        assert "OFFICEACE_USER_DATA_ROOT" not in config and "OFFICE_CLAW_DATA_DIR" not in config
    assert "/untrusted/tenant/path" not in config.values()
    assert str(process_root) not in str(spawn.await_args.args)
    for key in ["OFFICEACE_USER_DATA_ROOT", "OFFICE_CLAW_DATA_DIR", "OFFICE_CLAW_HOST_HOME"]:
        assert key not in spawn.await_args.kwargs["env"]
