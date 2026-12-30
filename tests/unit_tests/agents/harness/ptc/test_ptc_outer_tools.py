# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for direct PTC tool calls without a runnable script."""

import asyncio
from types import SimpleNamespace

from jiuwenswarm.agents.harness.ptc.manager import PTCScriptRunManager, RUN_NOT_FOUND
from jiuwenswarm.agents.harness.ptc.tools import RunCodeTool, WaitCodeTool


def test_wait_code_returns_error_for_unknown_run_without_affecting_active_run():
    async def exercise():
        manager = PTCScriptRunManager()
        tool = WaitCodeTool(manager=manager, session_id_provider=lambda: "session")
        missing = await asyncio.wait_for(tool.invoke({"run_id": "ptc_not_exist"}), timeout=1)
        assert f"[PTC Error: {RUN_NOT_FOUND}]" in missing
        assert "ptc_not_exist" in missing

        active = SimpleNamespace(run_id="ptc_active")
        manager._active_handlers["session"] = active

        result = await asyncio.wait_for(tool.invoke({"run_id": "ptc_not_exist"}), timeout=1)
        assert f"[PTC Error: {RUN_NOT_FOUND}]" in result
        assert "ptc_not_exist" in result
        assert manager._active_handlers["session"] is active

        streamed = [part async for part in tool.stream({"run_id": "ptc_not_exist"})]
        assert streamed == [result]

    asyncio.run(exercise())


def test_run_code_returns_error_for_empty_code_without_starting_runtime():
    async def exercise():
        manager = PTCScriptRunManager()
        tool = RunCodeTool(manager=manager, context_provider=lambda **_: SimpleNamespace(session_id="session"))
        result = await tool.invoke({"code": "", "description": "test"})
        assert result.startswith("[PTC Error: INVALID_ARGUMENTS]")
        assert not manager._active_handlers

    asyncio.run(exercise())
