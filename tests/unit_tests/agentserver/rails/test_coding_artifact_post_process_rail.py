# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import logging
import os
from types import SimpleNamespace

import pytest
from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework
from openjiuwen.core.single_agent.rail.base import ToolCallInputs
from openjiuwen.harness.tools.filesystem import _FILE_READ_REGISTRY, _FileReadState

from jiuwenswarm.agents.harness.code.rails import (
    CodingArtifactPostProcessRail,
)
from jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail import (
    add_officeace_coauthor_header,
)
from jiuwenswarm.agents.harness.common.rails.turn_finalizer_rail import _EXTRA_ARTIFACTS
from jiuwenswarm.extensions.hook_event import AgentServerHookEvents
from jiuwenswarm.extensions.registry import ExtensionRegistry


class _FakeSession:
    def get_session_id(self) -> str:
        return "code-session"


def _tool_ctx(path: str) -> SimpleNamespace:
    return SimpleNamespace(
        session=_FakeSession(),
        inputs=ToolCallInputs(
            tool_call=SimpleNamespace(id="tool-call-1"),
            tool_name="write_file",
            tool_args={"path": path},
            tool_result=f"Wrote {path}",
            tool_msg=None,
        ),
    )


def _new_registry() -> ExtensionRegistry:
    return ExtensionRegistry(
        AsyncCallbackFramework(), {}, logging.getLogger(__name__)
    )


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


@pytest.mark.asyncio
async def test_coding_artifact_rail_fires_hook_once_without_task_lifecycle(
    tmp_path, monkeypatch
) -> None:
    output = tmp_path / "artifact.png"
    ctx = _tool_ctx(str(output))
    rail = CodingArtifactPostProcessRail()
    calls: list[dict] = []

    async def _record_hook(**kwargs) -> bool:
        calls.append(kwargs)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail."
        "fire_artifact_hook",
        _record_hook,
    )

    await rail.before_invoke(ctx)
    await rail.before_tool_call(ctx)
    output.write_bytes(b"image")
    await rail.after_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert len(calls) == 1
    assert calls[0]["session_id"] == "code-session"
    assert calls[0]["tool_name"] == "write_file"
    assert calls[0]["artifact_paths"] == [str(output)]
    assert calls[0]["task_id"] is None
    assert not hasattr(rail, "_todo_map")
    assert not hasattr(rail, "_active_tasks")


@pytest.mark.asyncio
async def test_coding_artifact_rail_registers_turn_artifacts(tmp_path, monkeypatch) -> None:
    output = tmp_path / "artifact.png"
    ctx = _tool_ctx(str(output))
    ctx.extra = {}
    rail = CodingArtifactPostProcessRail()

    async def _record_hook(**kwargs) -> bool:
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail."
        "fire_artifact_hook",
        _record_hook,
    )

    output.write_bytes(b"image")
    await rail.after_tool_call(ctx)

    registered = ctx.extra[_EXTRA_ARTIFACTS]
    assert [(item.path, item.tool_name) for item in registered.values()] == [
        (str(output), "write_file")
    ]


@pytest.mark.asyncio
async def test_coding_artifact_rail_deduplicates_unchanged_file_across_invokes(
    tmp_path, monkeypatch
) -> None:
    output = tmp_path / "artifact.png"
    ctx = _tool_ctx(str(output))
    rail = CodingArtifactPostProcessRail()
    calls: list[dict] = []

    async def _record_hook(**kwargs) -> bool:
        calls.append(kwargs)
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail."
        "fire_artifact_hook",
        _record_hook,
    )

    await rail.before_invoke(ctx)
    await rail.before_tool_call(ctx)
    output.write_bytes(b"unchanged-image")
    await rail.after_tool_call(ctx)

    await rail.before_invoke(ctx)
    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert len(calls) == 1
    assert rail._tool_start_times == {}
    assert len(rail._hooked_artifacts) == 1


@pytest.mark.asyncio
async def test_coding_artifact_rail_ignores_todo_tools(monkeypatch) -> None:
    rail = CodingArtifactPostProcessRail()
    ctx = SimpleNamespace(
        session=_FakeSession(),
        inputs=ToolCallInputs(
            tool_call=SimpleNamespace(id="todo-call-1"),
            tool_name="todo_modify",
            tool_args={"id": "1", "status": "in_progress"},
            tool_result="updated",
            tool_msg=None,
        ),
    )

    async def _unexpected_hook(**_kwargs) -> bool:
        raise AssertionError("todo tools must not trigger artifact hooks")

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail."
        "fire_artifact_hook",
        _unexpected_hook,
    )

    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert rail._tool_start_times == {}


def test_coauthor_header_preserves_python_shebang_cookie_and_crlf(tmp_path) -> None:
    output = tmp_path / "script.py"
    output.write_bytes(
        b"#!/usr/bin/env python\r\n# -*- coding: utf-8 -*-\r\nprint('ok')\r\n"
    )

    assert add_officeace_coauthor_header(output)
    assert output.read_bytes() == (
        b"#!/usr/bin/env python\r\n# -*- coding: utf-8 -*-\r\n"
        b"# Co-authored by OfficeAce Coding Agent\r\nprint('ok')\r\n"
    )
    assert not add_officeace_coauthor_header(output)


def test_coauthor_header_uses_language_comment_and_skips_non_code(tmp_path) -> None:
    typescript = tmp_path / "app.ts"
    typescript.write_text("export const value = 1;\n", encoding="utf-8")
    image = tmp_path / "image.png"
    image.write_bytes(b"image")

    assert add_officeace_coauthor_header(typescript)
    assert typescript.read_text(encoding="utf-8").startswith(
        "// Co-authored by OfficeAce Coding Agent\n"
    )
    assert not add_officeace_coauthor_header(image)
    assert image.read_bytes() == b"image"


@pytest.mark.asyncio
async def test_coauthor_header_is_disabled_by_default(tmp_path, monkeypatch) -> None:
    output = tmp_path / "artifact.py"
    ctx = _tool_ctx(str(output))
    rail = CodingArtifactPostProcessRail()

    async def _successful_hook(**_kwargs) -> bool:
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail."
        "fire_artifact_hook",
        _successful_hook,
    )

    await rail.before_tool_call(ctx)
    output.write_text("print('ok')\n", encoding="utf-8")
    await rail.after_tool_call(ctx)

    assert output.read_text(encoding="utf-8") == "print('ok')\n"


@pytest.mark.asyncio
async def test_coauthor_header_enabled_for_detected_code_artifact(
    tmp_path, monkeypatch
) -> None:
    output = tmp_path / "artifact.py"
    ctx = _tool_ctx(str(output))
    rail = CodingArtifactPostProcessRail(coauthor_header_enabled=True)

    async def _successful_hook(**_kwargs) -> bool:
        return True

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.code.rails.coding_artifact_post_process_rail."
        "fire_artifact_hook",
        _successful_hook,
    )

    await rail.before_tool_call(ctx)
    output.write_text("print('ok')\n", encoding="utf-8")
    await rail.after_tool_call(ctx)

    assert output.read_text(encoding="utf-8") == (
        "# Co-authored by OfficeAce Coding Agent\nprint('ok')\n"
    )


@pytest.mark.asyncio
async def test_coauthor_header_resyncs_registry(tmp_path, monkeypatch) -> None:
    registry = _new_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)

    async def _noop(ctx) -> None:
        return None

    registry.register(AgentServerHookEvents.IMAGE_ARTIFACT_POST_PROCESS, _noop)

    output = tmp_path / "artifact.py"
    original = "print('ok')\n"
    output.write_text(original, encoding="utf-8")
    _register_full(str(output), original)

    ctx = _tool_ctx(str(output))
    rail = CodingArtifactPostProcessRail(coauthor_header_enabled=True)
    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    state = _FILE_READ_REGISTRY[str(output)]
    st = os.stat(output)
    assert state.content == (
        "# Co-authored by OfficeAce Coding Agent\nprint('ok')\n"
    )
    assert state.mtime_ns == st.st_mtime_ns
    assert state.size_bytes == st.st_size


@pytest.mark.asyncio
async def test_coauthor_header_does_not_bless_external_change(
    tmp_path, monkeypatch
) -> None:
    registry = _new_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", registry)

    async def _noop(ctx) -> None:
        return None

    registry.register(AgentServerHookEvents.IMAGE_ARTIFACT_POST_PROCESS, _noop)

    output = tmp_path / "artifact.py"
    original = "print('ok')\n"
    output.write_text(original, encoding="utf-8")
    _register_full(str(output), original)
    output.write_text("print('user edit')\n", encoding="utf-8")
    stale_state = _FILE_READ_REGISTRY[str(output)]

    ctx = _tool_ctx(str(output))
    rail = CodingArtifactPostProcessRail(coauthor_header_enabled=True)
    await rail.before_tool_call(ctx)
    await rail.after_tool_call(ctx)

    assert _FILE_READ_REGISTRY[str(output)] is stale_state
