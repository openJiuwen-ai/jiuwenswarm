# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A cancelled threaded startup must settle before shutdown can succeed."""

import asyncio
import threading
from unittest.mock import Mock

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


@pytest.fixture
def service(tmp_path, monkeypatch):
    from jiuwen_memory_entry.local import swarm
    from jiuwenswarm.agents.harness.common.memory import local_connection

    (tmp_path / "service.yaml").write_text("{}", encoding="utf-8")
    child = Mock(instance=None)
    child.home.run_dir = tmp_path / "run"
    child.closed_status.return_value = None
    child.force_stop.return_value = {"state": "killed"}
    monkeypatch.setattr(swarm, "SwarmLocalService", lambda home: child)
    monkeypatch.setattr(local_connection, "ensure_local_memory_connection", lambda *a, **kw: {"install_id": "test"})
    monkeypatch.setattr(local_connection, "sync_local_memory_default_model", lambda *a, **kw: None)
    return child


@pytest.mark.asyncio
async def test_local_timeout_reaps_child_once(tmp_path, service):
    loop_thread = threading.get_ident()

    def forced():
        assert threading.get_ident() != loop_thread
        service.request_stop.assert_called_once()
        return {"state": "killed"}

    service.force_stop.side_effect = forced
    owner = LocalMemoryServiceOwner()
    await owner.prepare({}, {"managed": True, "home": str(tmp_path)})
    await owner.close(timeout=0.01)
    await owner.close()
    service.request_stop.assert_called_once()
    service.force_stop.assert_called_once()


@pytest.mark.asyncio
async def test_worker_deadline_before_shutdown_event(tmp_path, service):
    owner = LocalMemoryServiceOwner()
    await owner.prepare({}, {"managed": True, "home": str(tmp_path)})
    owner.force_stop()
    owner.force_stop()
    await owner.close()
    service.request_stop.assert_called_once()
    service.force_stop.assert_called_once()
    with pytest.raises(RuntimeError, match="stopping"):
        await owner.prepare({}, {"managed": True})
