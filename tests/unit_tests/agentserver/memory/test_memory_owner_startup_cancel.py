# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A cancelled threaded startup must settle before shutdown can succeed."""

import asyncio
import threading

import pytest

from jiuwenswarm.server.runtime.memory_local_service import LocalMemoryServiceOwner


@pytest.mark.asyncio
async def test_cancelled_startup_is_retained_until_worker_close(tmp_path, monkeypatch):
    from jiuwen_memory_entry.local import swarm

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    stopping = threading.Event()
    (tmp_path / "service.yaml").write_text("{}", encoding="utf-8")

    class Service:
        def __init__(self, home):
            self.home = home

        def start(self):
            started.set()
            try:
                assert release.wait(5), "test did not release startup"
                assert stopping.is_set(), "Worker must signal stop before waiting"
                raise RuntimeError("startup stopped")
            finally:
                finished.set()

        def request_stop(self):
            stopping.set()

        def closed_status(self):
            return {"state": "closed"} if finished.is_set() else None

    monkeypatch.setattr(swarm, "SwarmLocalService", Service)
    owner = LocalMemoryServiceOwner()
    preparing = asyncio.create_task(owner.prepare({}, {"managed": True, "home": str(tmp_path)}))
    assert await asyncio.to_thread(started.wait, 3)
    try:
        preparing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await preparing
        closing = asyncio.create_task(owner.close())
        await asyncio.sleep(0)
        assert not closing.done(), "threaded startup is still active"
        release.set()
        await asyncio.wait_for(closing, 3)
        assert finished.is_set()
    finally:
        release.set()
        await owner.close()


@pytest.mark.asyncio
async def test_local_timeout_reaps_child_once():
    from unittest.mock import Mock

    service = Mock()
    service.closed_status.return_value = None
    service.force_stop.return_value = {"state": "killed"}
    owner = LocalMemoryServiceOwner()
    owner._owner = service
    await owner.close(timeout=0.01)
    await owner.close()
    service.request_stop.assert_called_once()
    service.force_stop.assert_called_once()


@pytest.mark.asyncio
async def test_worker_deadline_before_shutdown_event():
    from unittest.mock import Mock

    service = Mock()
    service.force_stop.return_value = {"state": "killed"}
    owner = LocalMemoryServiceOwner()
    owner._owner = service
    owner.force_stop()
    await owner.close()
    service.force_stop.assert_called_once()
    with pytest.raises(RuntimeError, match="stopping"):
        await owner.prepare({}, {"managed": True})
