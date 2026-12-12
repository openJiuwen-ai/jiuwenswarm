"""First-turn ownership, configuration and batch isolation regressions."""
from __future__ import annotations

import asyncio
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.config import load_models_config
from jiuwenswarm.runtime.service import AgentRuntime, RuntimeStateError
from jiuwenswarm.server.runtime.session import lifecycle
from scripts.run_eval_batch import batch_environment


def test_batch_roots_are_private_and_never_reused(tmp_path):
    before = os.environ.copy()
    root = tmp_path / "batch"
    env = batch_environment(root)
    assert env["JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY"] == "1"
    assert env["JIUWENSWARM_TASKS_DIR"] == str(root.resolve() / "tasks")
    assert env["JIUWENSWARM_TASK_REGISTRY_DIR"] == str(root.resolve() / "registry")
    with pytest.raises(FileExistsError):
        batch_environment(root)
    assert os.environ == before


def test_model_snapshot_does_not_copy_unrelated_config_or_share_model_fields():
    class Unrelated:
        def __deepcopy__(self, memo):
            raise AssertionError("model resolution traversed an unrelated config subtree")

    model = {"model_id": "demo", "model_client_config": {"model_name": "model"}}
    config = {
        "unrelated": Unrelated(),
        "models": {"defaults": [model], "agentos": [model], "groups": [{"members": ["demo"]}]},
    }
    snapshot = load_models_config(config)
    snapshot["defaults"][0]["model_client_config"]["model_name"] = "changed"
    snapshot["agentos"][0]["model_client_config"].clear()
    snapshot["groups"][0]["members"].clear()
    assert model == {"model_id": "demo", "model_client_config": {"model_name": "model"}}
    assert config["models"]["groups"][0]["members"] == ["demo"]


@pytest.mark.asyncio
async def test_cancel_during_claim_finishes_adoption_before_unlock(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    coordinator = SimpleNamespace(snapshot_session=lambda sid: None, register_session=AsyncMock())
    runtime = AgentRuntime(session_coordinator=coordinator)

    def claim(sid):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)

    monkeypatch.setattr(lifecycle, "claim_runtime", claim)
    task = asyncio.create_task(AgentRuntime._register_session(runtime, session_id="one", channel_id="web"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        assert runtime._session_runtime_locks["one"].locked()
        coordinator.register_session.assert_not_awaited()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    coordinator.register_session.assert_awaited_once()
    assert not runtime._session_runtime_locks["one"].locked()


@pytest.mark.asyncio
async def test_rejected_claim_does_not_register(monkeypatch):
    coordinator = SimpleNamespace(snapshot_session=lambda sid: None, register_session=AsyncMock())
    runtime = AgentRuntime(session_coordinator=coordinator)

    def reject(sid):
        raise OSError("durable claim failed")

    monkeypatch.setattr(lifecycle, "claim_runtime", reject)
    with pytest.raises(OSError, match="durable claim failed"):
        await AgentRuntime._register_session(runtime, session_id="one", channel_id="web")
    coordinator.register_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_first_chat_reuses_inflight_create_claim(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    claims = []
    sessions = {}
    runtime = AgentRuntime()

    async def register(sid, channel, policy):
        sessions[sid] = SimpleNamespace(state=object())

    def claim(sid):
        claims.append(sid)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)

    runtime._session_coordinator = SimpleNamespace(snapshot_session=sessions.get, register_session=register)
    monkeypatch.setattr(lifecycle, "claim_runtime", claim)
    request = SimpleNamespace(session_id="one", channel_id="web")
    create = asyncio.create_task(runtime._register_session(session_id="one", channel_id="web"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        chat = asyncio.create_task(runtime._ensure_session_registered(request))
        await asyncio.sleep(0)
        assert not chat.done()
    finally:
        release.set()
    await asyncio.gather(create, chat)
    assert claims == ["one"]


@pytest.mark.asyncio
async def test_close_drains_accepted_claim_and_rejects_late_registration(monkeypatch):
    runtime = AgentRuntime(initializer=AsyncMock())
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    claims = []

    def claim(sid):
        claims.append(sid)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)

    monkeypatch.setattr(lifecycle, "claim_runtime", claim)
    register = asyncio.create_task(runtime._register_session(session_id="one", channel_id="web"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        close = asyncio.create_task(runtime.close())
        await asyncio.sleep(0)
        assert runtime._closing and not close.done()
        with pytest.raises(RuntimeStateError):
            await runtime._register_session(session_id="late", channel_id="web")
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(register, close), timeout=5)
    assert claims == ["one"]
    assert runtime.get_session_snapshot("one").state.name == "CLOSED"
    assert not runtime._pending_session_registrations
