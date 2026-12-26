# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""DeepResearch 产物心跳双键下传测试(评审 2026-12-26 Must Fix)。

心跳按双键写入:workflow_id(执行态键)+ 帧原始 id(看门狗登记键)。
bridge/alias 恢复场景两者不同——单写执行态键会让续期静默失效,
DeepResearch 退回基线 1800s 总时长误杀且无观测手段。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.agents.harness.common.tools.deepresearch import execution as de
from jiuwenswarm.agents.harness.common.tools.deepresearch import tools as dr_tools
from jiuwenswarm.common import tool_activity


def test_bind_records_frame_tool_call_id() -> None:
    """rail 侧 bind 下传帧原始 id:context 双键齐备。"""
    token = de.bind_deepresearch_execution_context(
        tool_call_id="wf-OLD",
        frame_tool_call_id="chatcmpl-tool-NEW",
        state=None,
        user_input=None,
        model=None,
        save_state=lambda _state: None,
    )
    try:
        bound = de._execution_context.get()
        assert bound is not None
        assert bound.tool_call_id == "wf-OLD"
        assert bound.frame_tool_call_id == "chatcmpl-tool-NEW"
    finally:
        de._execution_context.reset(token)


def test_bind_defaults_frame_tool_call_id_to_empty() -> None:
    token = de.bind_deepresearch_execution_context(
        tool_call_id="wf-OLD",
        state=None,
        user_input=None,
        model=None,
        save_state=lambda _state: None,
    )
    try:
        assert de._execution_context.get().frame_tool_call_id == ""
    finally:
        de._execution_context.reset(token)


@pytest.mark.asyncio
async def test_call_sdk_forwards_both_heartbeat_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """_call_sdk 双键经私有通道下传给 _call_deepresearch_stream_impl。"""
    captured: dict[str, Any] = {}

    async def fake_impl(**kwargs: Any) -> str:
        captured.update(kwargs)
        return "{}"

    monkeypatch.setattr(de, "_call_deepresearch_stream_impl", fake_impl)
    context = SimpleNamespace(
        tool_call_id="wf-OLD",
        frame_tool_call_id="chatcmpl-tool-NEW",
        mcp_context_provider=None,
        mcp_servers=None,
    )

    await de._call_sdk(context, action="start", query="q")

    assert captured["_tool_call_id"] == "wf-OLD"
    assert captured["_frame_tool_call_id"] == "chatcmpl-tool-NEW"


def test_note_execution_heartbeat_writes_both_keys() -> None:
    """双键心跳:workflow_id + 帧原始 id 各一条。"""
    wf_token = dr_tools._deepresearch_tool_call_id_ctx.set("wf-OLD")
    frame_token = dr_tools._deepresearch_frame_tool_call_id_ctx.set("chatcmpl-tool-NEW")
    try:
        dr_tools._note_execution_heartbeat()
        assert tool_activity.last_tool_activity("wf-OLD") is not None
        assert tool_activity.last_tool_activity("chatcmpl-tool-NEW") is not None
    finally:
        dr_tools._deepresearch_tool_call_id_ctx.reset(wf_token)
        dr_tools._deepresearch_frame_tool_call_id_ctx.reset(frame_token)
        tool_activity.clear_tool_activity("wf-OLD")
        tool_activity.clear_tool_activity("chatcmpl-tool-NEW")


def test_note_execution_heartbeat_single_key_when_ids_match() -> None:
    """首调/interaction 重写场景:两键相同,只写一条(不重复)。"""
    wf_token = dr_tools._deepresearch_tool_call_id_ctx.set("wf-SAME")
    frame_token = dr_tools._deepresearch_frame_tool_call_id_ctx.set("wf-SAME")
    try:
        dr_tools._note_execution_heartbeat()
        assert tool_activity.last_tool_activity("wf-SAME") is not None
    finally:
        dr_tools._deepresearch_tool_call_id_ctx.reset(wf_token)
        dr_tools._deepresearch_frame_tool_call_id_ctx.reset(frame_token)
        tool_activity.clear_tool_activity("wf-SAME")


def test_note_execution_heartbeat_noop_without_context() -> None:
    """stream 直调等无下传链路的场景:contextvar 为空,心跳 no-op 不报错。"""
    wf_token = dr_tools._deepresearch_tool_call_id_ctx.set("")
    frame_token = dr_tools._deepresearch_frame_tool_call_id_ctx.set("")
    try:
        dr_tools._note_execution_heartbeat()  # 不应抛异常
        assert tool_activity.last_tool_activity("") is None
    finally:
        dr_tools._deepresearch_tool_call_id_ctx.reset(wf_token)
        dr_tools._deepresearch_frame_tool_call_id_ctx.reset(frame_token)


def test_stylize_bridge_timeout_wraps_write_phase(monkeypatch: pytest.MonkeyPatch) -> None:
    """检视 2026-12-26:超时块必须同时包住 stdin 写入与读取/等待。

    用假进程模拟 stdin 写入挂起:超时后转 DeepResearchRuntimeError,
    由 _generate_report_html 的离线回退兜底。
    """
    import asyncio

    from jiuwenswarm.agents.harness.common.tools.deepresearch import (
        runtime as dr_runtime,
    )

    class _FakeProcess:
        returncode = None
        stderr = None

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

        async def wait(self) -> int:
            return 0

    async def hang_write(_process, _payload) -> None:
        await asyncio.sleep(3600)

    monkeypatch.setattr(dr_runtime, "_write_bridge_request", hang_write)
    monkeypatch.setattr(dr_runtime, "resolve_python_executable", lambda: "python")
    monkeypatch.setattr(dr_runtime, "_bridge_script", lambda: "bridge.py")
    monkeypatch.setattr(dr_runtime, "_encode_bridge_request", lambda *a, **k: b"payload")
    # artifact 用真实临时文件 + dup fd:contextmanager 收尾会
    # os.close(artifact.descriptor) 并对 path 做 lstat 校验。
    import os
    import tempfile
    from pathlib import Path

    # 临时文件名需存活到断言结束,fd 由 dup 语义持有,故手动管理生命周期
    tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")  # noqa: SIM115
    tmp_file.close()
    dup_fd = os.dup(1)
    artifact = SimpleNamespace(
        path=Path(tmp_file.name),
        descriptor=dup_fd,
        directory_identity=(0, 0),
        file_identity=(0, 0),
    )
    monkeypatch.setattr(dr_runtime, "_create_bridge_artifact", lambda: artifact)

    created: list[Any] = []

    async def fake_exec(*_args, **_kwargs):
        proc = _FakeProcess()
        created.append(proc)
        return proc

    monkeypatch.setattr(dr_runtime.asyncio, "create_subprocess_exec", fake_exec)

    class _FakeManager:
        def track_process(self, *_a, **_k) -> None:
            return None

    async def run() -> None:
        async with dr_runtime.stylize_report_archive(
            final_result={},
            llm_config={},
            llm_auth={},
            tls={},
            manager=_FakeManager(),
            session_id="sess",
        ) as _styled:
            pass

    monkeypatch.setenv("DEEPRESEARCH_STYLIZE_BRIDGE_TIMEOUT_S", "0.05")
    try:
        with pytest.raises(dr_runtime.DeepResearchRuntimeError, match="sdk_bridge_stylize_timeout"):
            asyncio.run(run())
    finally:
        # dup fd 已由 stylize_report_archive 收尾 os.close 关闭
        import contextlib

        with contextlib.suppress(OSError):
            os.unlink(tmp_file.name)
    monkeypatch.delenv("DEEPRESEARCH_STYLIZE_BRIDGE_TIMEOUT_S")
    assert created, "bridge subprocess should have been spawned"
