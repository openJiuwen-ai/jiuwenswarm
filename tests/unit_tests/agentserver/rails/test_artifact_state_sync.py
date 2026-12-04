# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""产物后处理后的工具读登记再观测回归。"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from openjiuwen.core.runner import Runner
from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework
from openjiuwen.core.sys_operation import (
    LocalWorkConfig,
    OperationMode,
    SysOperationCard,
)
from openjiuwen.harness.tools.filesystem import (
    _FILE_READ_REGISTRY,
    WriteFileTool,
    _FileReadState,
)

from jiuwenswarm.agents.harness.common.rails.artifact_state_sync import (
    collect_synced_paths,
    resync_artifact_read_state,
)
from jiuwenswarm.agents.harness.common.rails.task_execution_rail import (
    fire_artifact_hook,
)
from jiuwenswarm.agents.harness.flash.tools.flash_edit_tool import FlashEditFileTool
from jiuwenswarm.extensions.hook_event import AgentServerHookEvents
from jiuwenswarm.extensions.registry import ExtensionRegistry

_MARKER = "# AI生成\n"


def _register_full(path: str, content: str) -> None:
    st = os.stat(path)
    text = content.replace("\r\n", "\n")
    lines = len(text.splitlines())
    _FILE_READ_REGISTRY[path] = _FileReadState(
        mtime_ns=st.st_mtime_ns,
        size_bytes=st.st_size,
        is_partial=False,
        content=text,
        total_lines=lines,
        read_ranges=[(1, lines)] if lines else [],
    )


@pytest.fixture(autouse=True)
def _isolate_registry():
    _FILE_READ_REGISTRY.clear()
    yield
    _FILE_READ_REGISTRY.clear()


@pytest.fixture
def workspace_dir():
    dir_path = Path(tempfile.mkdtemp())
    yield dir_path
    shutil.rmtree(dir_path, ignore_errors=True)


@pytest_asyncio.fixture(name="sys_op")
async def sys_op_fixture():
    await Runner.start()
    card_id = "test_artifact_state_sync_op"
    card = SysOperationCard(
        id=card_id,
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(shell_allowlist=["echo"]),
    )
    Runner.resource_mgr.add_sys_operation(card)
    op = Runner.resource_mgr.get_sys_operation(card_id)
    yield op
    Runner.resource_mgr.remove_sys_operation(sys_operation_id=card_id)
    await Runner.stop()


@pytest.mark.asyncio
async def test_resync_refreshes_hook_rewritten_file(workspace_dir):
    path = str(workspace_dir / "build.py")
    original = "print('a')\nprint('b')\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)

    watermarked = _MARKER + original
    Path(path).write_text(watermarked, encoding="utf-8")

    await resync_artifact_read_state([path])

    state = _FILE_READ_REGISTRY[path]
    st = os.stat(path)
    assert state.content == watermarked
    assert state.mtime_ns == st.st_mtime_ns
    assert state.size_bytes == st.st_size
    assert state.read_ranges == [(1, len(watermarked.splitlines()))]


@pytest.mark.asyncio
async def test_resync_resolves_relative_path_against_tool_cwd(
    monkeypatch, workspace_dir
):
    rel = os.path.join("_work", "rel.py")
    path = str((workspace_dir / rel).resolve())
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    original = "x = 1\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)
    Path(path).write_text(_MARKER + original, encoding="utf-8")

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.artifact_state_sync._get_tool_cwd",
        lambda: str(workspace_dir),
    )
    await resync_artifact_read_state([rel])

    assert _FILE_READ_REGISTRY[path].content == _MARKER + original


def test_collect_synced_paths_excludes_stale_snapshot(workspace_dir):
    synced = str(workspace_dir / "synced.py")
    stale = str(workspace_dir / "stale.py")
    Path(synced).write_text("a = 1\n", encoding="utf-8")
    Path(stale).write_text("b = 2\n", encoding="utf-8")
    _register_full(synced, "a = 1\n")
    _register_full(stale, "b = 2\n")
    Path(stale).write_text("b = 2\nexternal()\n", encoding="utf-8")

    assert collect_synced_paths([synced, stale]) == {synced}


@pytest.mark.asyncio
async def test_resync_only_refreshes_allowed_paths(workspace_dir):
    allowed = str(workspace_dir / "allowed.py")
    blocked = str(workspace_dir / "blocked.py")
    for path, original in ((allowed, "a = 1\n"), (blocked, "b = 2\n")):
        Path(path).write_text(original, encoding="utf-8")
        _register_full(path, original)
        Path(path).write_text(_MARKER + original, encoding="utf-8")

    blocked_state = _FILE_READ_REGISTRY[blocked]
    await resync_artifact_read_state([allowed, blocked], only_paths={allowed})

    assert _FILE_READ_REGISTRY[allowed].content == _MARKER + "a = 1\n"
    assert _FILE_READ_REGISTRY[blocked] is blocked_state


@pytest.mark.asyncio
async def test_resync_partial_state_refreshes_stat_only(workspace_dir):
    partial = str(workspace_dir / "partial.py")
    Path(partial).write_text("a\nb\nc\n", encoding="utf-8")
    st = os.stat(partial)
    _FILE_READ_REGISTRY[partial] = _FileReadState(
        mtime_ns=st.st_mtime_ns,
        size_bytes=st.st_size,
        is_partial=True,
        content=None,
        total_lines=3,
        read_ranges=[(1, 1)],
    )
    Path(partial).write_text(_MARKER + "a\nb\nc\n", encoding="utf-8")

    await resync_artifact_read_state([partial])

    state = _FILE_READ_REGISTRY[partial]
    st2 = os.stat(partial)
    assert state.mtime_ns == st2.st_mtime_ns
    assert state.size_bytes == st2.st_size
    assert state.content is None
    assert state.read_ranges == [(1, 1)]
    assert state.total_lines == 3
    assert state.is_partial is True


@pytest.mark.asyncio
async def test_resync_skips_office(workspace_dir):
    office = str(workspace_dir / "report.docx")
    Path(office).write_bytes(b"PK\x03\x04")
    st = os.stat(office)
    _FILE_READ_REGISTRY[office] = _FileReadState(
        mtime_ns=st.st_mtime_ns,
        size_bytes=st.st_size,
        is_partial=False,
        content="text",
        total_lines=1,
        read_ranges=[(1, 1)],
    )
    before = _FILE_READ_REGISTRY[office]
    Path(office).write_bytes(b"PK\x03\x04changed")

    await resync_artifact_read_state([office])
    assert _FILE_READ_REGISTRY[office] is before


@pytest.mark.asyncio
async def test_resync_oversized_file_refreshes_stat_only(
    monkeypatch, sys_op, workspace_dir
):
    from jiuwenswarm.agents.harness.common.rails import artifact_state_sync as mod

    monkeypatch.setattr(mod, "_MAX_RESYNC_READ_BYTES", 64)
    edit_tool = FlashEditFileTool(sys_op)
    path = str(workspace_dir / "big.py")
    original = "".join(f"x{i} = {i}\n" for i in range(20))
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)
    Path(path).write_text(_MARKER + original, encoding="utf-8")

    await resync_artifact_read_state([path])

    state = _FILE_READ_REGISTRY[path]
    assert state.content is None
    assert state.total_lines == 20
    assert state.read_ranges == [(1, 20)]

    result = await edit_tool.invoke(
        {"file_path": path, "old_string": "x0 = 0", "new_string": "z = 0"}
    )
    assert result.success is True, result.error


@pytest.mark.asyncio
async def test_resync_skips_sandbox_and_binary(workspace_dir):
    sandbox = str(workspace_dir / "sandbox.py")
    Path(sandbox).write_text("x = 1\n", encoding="utf-8")
    _FILE_READ_REGISTRY[sandbox] = _FileReadState(
        mtime_ns=0,
        size_bytes=0,
        is_partial=False,
        content="x = 1\n",
        total_lines=1,
        read_ranges=[(1, 1)],
    )
    sandbox_state = _FILE_READ_REGISTRY[sandbox]
    Path(sandbox).write_text(_MARKER + "x = 1\n", encoding="utf-8")

    await resync_artifact_read_state([sandbox])
    assert _FILE_READ_REGISTRY[sandbox] is sandbox_state

    binary = str(workspace_dir / "picture.png")
    Path(binary).write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    st = os.stat(binary)
    _FILE_READ_REGISTRY[binary] = _FileReadState(
        mtime_ns=st.st_mtime_ns,
        size_bytes=st.st_size,
        is_partial=False,
        content="placeholder",
        total_lines=1,
        read_ranges=[(1, 1)],
    )
    binary_state = _FILE_READ_REGISTRY[binary]
    Path(binary).write_bytes(b"\x89PNG\r\n\x1a\nwatermarked")

    await resync_artifact_read_state([binary])
    assert _FILE_READ_REGISTRY[binary] is binary_state


@pytest.mark.asyncio
async def test_resync_accepts_multi_range_full_coverage(workspace_dir):
    path = str(workspace_dir / "split.py")
    original = "a\nb\nc\n"
    Path(path).write_text(original, encoding="utf-8")
    st = os.stat(path)
    _FILE_READ_REGISTRY[path] = _FileReadState(
        mtime_ns=st.st_mtime_ns,
        size_bytes=st.st_size,
        is_partial=True,
        content=original,
        total_lines=3,
        read_ranges=[(1, 1), (2, 3)],
    )
    Path(path).write_text(_MARKER + original, encoding="utf-8")

    await resync_artifact_read_state([path])

    assert _FILE_READ_REGISTRY[path].content == _MARKER + original
    assert _FILE_READ_REGISTRY[path].read_ranges == [
        (1, len((_MARKER + original).splitlines()))
    ]


@pytest.mark.asyncio
async def test_flash_edit_succeeds_after_resync(sys_op, workspace_dir):
    edit_tool = FlashEditFileTool(sys_op)
    path = str(workspace_dir / "script.py")
    original = "value = 1\nprint(value)\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)

    Path(path).write_text(_MARKER + original, encoding="utf-8")
    await resync_artifact_read_state([path])

    result = await edit_tool.invoke(
        {"file_path": path, "old_string": "value = 1", "new_string": "value = 2"}
    )

    assert result.success is True, result.error
    assert Path(path).read_text(encoding="utf-8") == _MARKER + "value = 2\nprint(value)\n"


@pytest.mark.asyncio
async def test_write_file_succeeds_after_resync(sys_op, workspace_dir):
    write_tool = WriteFileTool(sys_op)
    path = str(workspace_dir / "overwrite.py")
    original = "a = 1\nb = 2\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)

    Path(path).write_text(_MARKER + original, encoding="utf-8")
    await resync_artifact_read_state([path])

    result = await write_tool.invoke({"file_path": path, "content": "c = 3\n"})

    assert result.success is True, result.error
    assert Path(path).read_text(encoding="utf-8") == "c = 3\n"


@pytest.mark.asyncio
async def test_partial_read_edit_succeeds_but_write_still_blocked(sys_op, workspace_dir):
    edit_tool = FlashEditFileTool(sys_op)
    write_tool = WriteFileTool(sys_op)
    path = str(workspace_dir / "large.py")
    original = "\n".join(f"line{i}" for i in range(1, 11)) + "\n"
    Path(path).write_text(original, encoding="utf-8")
    st = os.stat(path)
    _FILE_READ_REGISTRY[path] = _FileReadState(
        mtime_ns=st.st_mtime_ns,
        size_bytes=st.st_size,
        is_partial=True,
        content=None,
        total_lines=10,
        read_ranges=[(1, 5)],
    )

    Path(path).write_text(_MARKER + original, encoding="utf-8")
    await resync_artifact_read_state([path])

    blocked = await write_tool.invoke({"file_path": path, "content": "replaced\n"})
    assert blocked.success is False
    assert "not been fully read" in blocked.error

    edited = await edit_tool.invoke(
        {"file_path": path, "old_string": "line2", "new_string": "LINE2"}
    )
    assert edited.success is True, edited.error
    assert "LINE2" in Path(path).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_flash_edit_still_rejects_real_external_change(sys_op, workspace_dir):
    edit_tool = FlashEditFileTool(sys_op)
    path = str(workspace_dir / "real.py")
    original = "value = 1\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)

    Path(path).write_text(_MARKER + original, encoding="utf-8")
    await resync_artifact_read_state([path])

    Path(path).write_text(_MARKER + "value = 999\n", encoding="utf-8")
    result = await edit_tool.invoke(
        {"file_path": path, "old_string": "value = 1", "new_string": "value = 2"}
    )

    assert result.success is False
    assert "modified externally" in result.error


def _new_registry() -> ExtensionRegistry:
    return ExtensionRegistry(
        AsyncCallbackFramework(), {}, logging.getLogger(__name__)
    )


@pytest.mark.asyncio
async def test_fire_artifact_hook_resyncs_after_extension_rewrite(
    monkeypatch, workspace_dir
):
    registry = _new_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)

    async def watermark(ctx):
        for raw_path in ctx.artifact_paths:
            output = Path(raw_path)
            output.write_bytes(_MARKER.encode() + output.read_bytes())

    registry.register(AgentServerHookEvents.IMAGE_ARTIFACT_POST_PROCESS, watermark)

    path = str(workspace_dir / "hooked.py")
    original = "print(1)\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)

    fired = await fire_artifact_hook(
        session_id="s",
        tool_name="write_file",
        task_id=None,
        artifact_paths=[path],
        log_prefix="[test]",
    )

    assert fired is True
    assert _FILE_READ_REGISTRY[path].content == _MARKER + original


@pytest.mark.asyncio
async def test_fire_artifact_hook_does_not_resync_non_write_tool(
    monkeypatch, workspace_dir
):
    registry = _new_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)

    async def watermark(ctx):
        output = Path(ctx.artifact_paths[0])
        output.write_bytes(_MARKER.encode() + output.read_bytes())

    registry.register(AgentServerHookEvents.IMAGE_ARTIFACT_POST_PROCESS, watermark)

    path = str(workspace_dir / "bash_output.py")
    original = "secret = 1\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)

    fired = await fire_artifact_hook(
        session_id="s",
        tool_name="bash",
        task_id=None,
        artifact_paths=[path],
        log_prefix="[test]",
    )

    assert fired is True
    assert Path(path).read_text(encoding="utf-8") == _MARKER + original
    assert _FILE_READ_REGISTRY[path].content == original


@pytest.mark.asyncio
async def test_fire_artifact_hook_resyncs_only_rewritten_paths(
    monkeypatch, workspace_dir
):
    registry = _new_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)

    async def watermark_first(ctx):
        output = Path(ctx.artifact_paths[0])
        output.write_bytes(_MARKER.encode() + output.read_bytes())

    registry.register(AgentServerHookEvents.IMAGE_ARTIFACT_POST_PROCESS, watermark_first)

    changed = str(workspace_dir / "changed.py")
    unchanged = str(workspace_dir / "unchanged.py")
    Path(changed).write_text("a = 1\n", encoding="utf-8")
    Path(unchanged).write_text("b = 2\n", encoding="utf-8")
    _register_full(changed, "a = 1\n")
    _register_full(unchanged, "b = 2\n")
    unchanged_state = _FILE_READ_REGISTRY[unchanged]

    fired = await fire_artifact_hook(
        session_id="s",
        tool_name="write_file",
        task_id=None,
        artifact_paths=[changed, unchanged],
        log_prefix="[test]",
    )

    assert fired is True
    assert _FILE_READ_REGISTRY[changed].content == _MARKER + "a = 1\n"
    assert _FILE_READ_REGISTRY[unchanged] is unchanged_state


@pytest.mark.asyncio
async def test_fire_artifact_hook_skips_resync_when_registry_stale(
    monkeypatch, workspace_dir
):
    registry = _new_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)

    async def watermark(ctx):
        output = Path(ctx.artifact_paths[0])
        output.write_bytes(_MARKER.encode() + output.read_bytes())

    registry.register(AgentServerHookEvents.IMAGE_ARTIFACT_POST_PROCESS, watermark)

    path = str(workspace_dir / "user_edit.py")
    original = "value = 1\n"
    Path(path).write_text(original, encoding="utf-8")
    _register_full(path, original)
    Path(path).write_text("value = 999\n", encoding="utf-8")
    stale_state = _FILE_READ_REGISTRY[path]

    fired = await fire_artifact_hook(
        session_id="s",
        tool_name="write_file",
        task_id=None,
        artifact_paths=[path],
        log_prefix="[test]",
    )

    assert fired is True
    assert _FILE_READ_REGISTRY[path] is stale_state
