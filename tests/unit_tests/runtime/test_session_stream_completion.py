import asyncio
from collections.abc import AsyncIterator

import pytest

from jiuwenswarm.runtime.session import RuntimeSessionCoordinator, SessionPersistencePolicy, SessionWorkKind
from jiuwenswarm.runtime.session.model import SessionExecutionSnapshot, SessionExecutionState


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["running", "succeeded", "scheduler", "close"])
async def test_stream_failure_reaches_consumer_after_buffer(fault: str) -> None:
    coordinator = RuntimeSessionCoordinator(stream_buffer_size=1)
    await coordinator.register_session("s", "process", SessionPersistencePolicy.PERSISTENT)
    seen = []
    commits = []

    def commit(snapshot: SessionExecutionSnapshot) -> None:
        commits.append(snapshot)
        if snapshot.state.value == fault:
            raise RuntimeError(fault)

    class Source:
        async def __aiter__(self) -> AsyncIterator[str]:
            yield "buffered"

        async def aclose(self) -> None:
            if fault == "close":
                raise RuntimeError(fault)

    coordinator._registry.set_before_change(commit)
    if fault == "scheduler":
        await coordinator._scheduler.close()
    try:
        async with asyncio.timeout(1):
            with pytest.raises(RuntimeError, match=fault):
                async for item in coordinator.run_stream("s", "r", SessionWorkKind.CHAT_STREAM, Source):
                    seen.append(item)
        assert seen == ([] if fault in {"running", "scheduler"} else ["buffered"])
        handle = coordinator._registry.get(commits[-1].execution_id)
        assert handle.state is SessionExecutionState.FAILED
        assert handle.task is None
        assert handle.terminal_event.is_set()
    finally:
        coordinator._registry.set_before_change(None)
        await coordinator.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [SessionWorkKind.CHAT_STREAM, SessionWorkKind.SESSION_MESSAGE])
async def test_cancel_with_full_buffer_delivers_pending_item_before_cancel(kind: SessionWorkKind) -> None:
    coordinator = RuntimeSessionCoordinator(stream_buffer_size=1)
    await coordinator.register_session("s", "process", SessionPersistencePolicy.PERSISTENT)
    full = asyncio.Event()

    class Source:
        async def __aiter__(self) -> AsyncIterator[str]:
            yield "first"
            yield "buffered"
            full.set()
            yield "blocked"

        async def aclose(self) -> None:
            raise RuntimeError("secondary cleanup error")

    stream = coordinator.run_stream("s", "r", kind, Source)
    try:
        async with asyncio.timeout(1):
            assert await anext(stream) == "first"
            await full.wait()
            await coordinator.cancel_execution("s", request_id="r")
            assert await anext(stream) == "buffered"
            with pytest.raises(asyncio.CancelledError):
                await anext(stream)
            assert not coordinator._registry.active()
    finally:
        await stream.aclose()
        await coordinator.close()
