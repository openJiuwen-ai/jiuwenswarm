"""Host contention must not stall independent reads or stop requests."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.personal_context import host_api as module


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "get_config", lambda: {})
    monkeypatch.setattr(module, "get_default_models", lambda _config=None: [])
    instance = module.PersonalContextHostAPI(home=tmp_path / "pcs")
    yield instance
    instance._personal_context.shutdown()


@pytest.mark.asyncio
async def test_cancelled_waiter_does_not_release_another_writer(host):
    await host._operation_lock.acquire()
    task = asyncio.create_task(host.set_agent_use_enabled(True))
    try:
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert host._operation_lock.locked()
    finally:
        host._operation_lock.release()


@pytest.mark.asyncio
async def test_failed_stop_is_reported_and_next_request_can_retry(host, monkeypatch):
    stop = AsyncMock(side_effect=[ValueError("test failure"), None])
    monkeypatch.setattr(host._personal_context, "stop_fetch_run", stop)
    with pytest.raises(ValueError, match="test failure"):
        await host.stop_fetch_run("notes")
    assert host._fetch_run_stop_tasks == {}
    assert await host.stop_fetch_run("notes") == {"ok": True}
    assert stop.await_count == 2
