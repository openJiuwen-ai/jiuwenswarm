"""The launch context lives inside the trusted invocation and is always reset."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.sys_operation.local.process_launcher import create_process
from jiuwenswarm.server.runtime.runtime_guard_tool import bind_guarded_tool


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["return", "raise", "cancel", "stream"])
async def test_tool_binding_ignores_model_identity_and_closes(finish):
    factory = AsyncMock(return_value="unprotected")
    entered = asyncio.Event()
    captured = []

    class Execution:
        def __init__(self, **kwargs):
            captured.append(kwargs)
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            self.closed = True

        async def launch(self, original, *_args, **_kwargs):
            assert original is factory
            return "protected"

    executions = []

    def build(**kwargs):
        execution = Execution(**kwargs)
        executions.append(execution)
        return execution

    async def invoke(_inputs, **_kwargs):
        assert await create_process(factory) == "protected"
        entered.set()
        if finish == "raise":
            raise RuntimeError("tool error")
        if finish == "cancel":
            await asyncio.Event().wait()
        return "done"

    async def stream(_inputs, **_kwargs):
        yield await create_process(factory)

    tool = SimpleNamespace(invoke=invoke, stream=stream)
    bind_guarded_tool(tool, session_id="trusted-session", execution_factory=build)
    inputs = {"tool_call_id": "forged", "session_id": "forged"}
    kwargs = {"tool_call_id": "trusted-call", "session": SimpleNamespace(write_stream=AsyncMock())}
    if finish == "stream":
        assert [item async for item in tool.stream(inputs, **kwargs)] == ["protected"]
    elif finish == "raise":
        with pytest.raises(RuntimeError, match="tool error"):
            await tool.invoke(inputs, **kwargs)
    elif finish == "cancel":
        task = asyncio.create_task(tool.invoke(inputs, **kwargs))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert await tool.invoke(inputs, **kwargs) == "done"
    assert executions[0].closed
    assert captured[0]["session_id"] == "trusted-session"
    assert captured[0]["tool_call_id"] == "trusted-call"
    assert await create_process(factory) == "unprotected"


@pytest.mark.asyncio
async def test_missing_trusted_call_id_refuses_invocation():
    tool = SimpleNamespace(invoke=AsyncMock(), stream=AsyncMock())
    build = AsyncMock()
    bind_guarded_tool(tool, session_id="s", execution_factory=build)
    with pytest.raises(ValueError, match="SDK tool call id"):
        await tool.invoke({"tool_call_id": "model-value"})
    build.assert_not_called()
