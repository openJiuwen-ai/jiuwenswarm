# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest
from agent_gateway.auth import login_credentials, model_catalog

from jiuwenswarm.server.worker.execution_host import WorkerExecutionHost


@pytest.fixture
def host(monkeypatch) -> SimpleNamespace:
    monkeypatch.setattr(model_catalog, "_updated_listeners", [])
    monkeypatch.setattr(model_catalog, "_update_missed", False)
    worker = object.__new__(WorkerExecutionHost)
    pushes: asyncio.Queue = asyncio.Queue()

    async def send_push(message):
        await pushes.put((message, threading.current_thread()))
        return True

    monkeypatch.setattr(worker, "send_push", send_push, raising=False)
    return SimpleNamespace(worker=worker, pushes=pushes)


async def _start(worker) -> asyncio.Task:
    task = asyncio.create_task(worker._run_login_refresh())
    async with asyncio.timeout(5):
        while not model_catalog._updated_listeners:
            await asyncio.sleep(0)
    return task


@pytest.mark.asyncio
async def test_catalog_change_in_a_background_thread_pushes_models_updated(host):
    task = await _start(host.worker)
    try:
        await asyncio.to_thread(model_catalog._updated_listeners[0])
        message, thread = await asyncio.wait_for(host.pushes.get(), 5)
        assert message["channel_id"] == "web"
        assert message["payload"] == {"event_type": "models.updated"}
        assert thread is threading.current_thread(), "the push must run on the worker loop"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await host.worker._close_background_tasks()


@pytest.mark.asyncio
async def test_change_before_the_listener_is_registered_is_still_pushed(host, monkeypatch):
    """The Worker answers models.list seconds before it registers the listener."""
    monkeypatch.setattr(model_catalog, "_update_missed", True)
    task = await _start(host.worker)
    try:
        message, _ = await asyncio.wait_for(host.pushes.get(), 5)
        assert message["payload"] == {"event_type": "models.updated"}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await host.worker._close_background_tasks()


@pytest.mark.asyncio
async def test_cancelling_the_login_refresh_removes_the_listener(host):
    task = await _start(host.worker)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert model_catalog._updated_listeners == []


@pytest.mark.asyncio
async def test_login_refresh_still_requests_credential_renewal(host, monkeypatch):
    pending = [["jwc-ref"]]
    monkeypatch.setattr(login_credentials, "refs_due_for_refresh", lambda: pending.pop() if pending else [])
    monkeypatch.setattr(login_credentials.run_refresh_requests, "__kwdefaults__", {"interval_s": 0.01})
    task = await _start(host.worker)
    try:
        message, _ = await asyncio.wait_for(host.pushes.get(), 5)
        assert message["payload"]["credential_ref"] == "jwc-ref"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
