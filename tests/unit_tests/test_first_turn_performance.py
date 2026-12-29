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


def test_turn_snapshot_isolated_and_invalidated(tmp_path, monkeypatch):
    from jiuwenswarm.common import config
    from jiuwenswarm.common.runtime_model_config import runtime_model_config

    path = tmp_path / "config.yaml"
    path.write_text("sandbox: {url: '${JW_ENDPOINT}'}\n", encoding="utf-8")
    monkeypatch.setenv("JW_ENDPOINT", "first")
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    reads = []
    load = config._load_config

    def counted(source):
        reads.append(source)
        return load(source)

    monkeypatch.setattr(config, "_load_config", counted)
    with config.turn_config_scope():
        config.get_config()["sandbox"]["url"] = "mutated"
        with config.turn_config_scope(), runtime_model_config({"model_id": "local"}):
            assert config.get_config()["models"]["defaults"] == [{"model_id": "local"}]
        snapshot = config.get_config()
        assert snapshot["sandbox"]["url"] == "first"
        assert "models" not in snapshot
        assert len(reads) == 1
        monkeypatch.setenv("JW_ENDPOINT", "second")
        assert config.get_config()["sandbox"]["url"] == "second"
        path.write_text("sandbox: {url: third}\n", encoding="utf-8")
        assert config.get_config()["sandbox"]["url"] == "third"
    assert config.get_config()["sandbox"]["url"] == "third"
    assert len(reads) == 4


@pytest.mark.asyncio
async def test_turn_snapshot_revoked_for_detached_tasks(tmp_path, monkeypatch):
    from jiuwenswarm.common import config

    path = tmp_path / "config.yaml"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    reads = []
    monkeypatch.setattr(config, "_load_config", lambda source: reads.append(source) or {})
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    ready = asyncio.Event()

    async def detached():
        await ready.wait()
        config.get_config()

    with config.turn_config_scope():
        config.get_config()
        await asyncio.to_thread(config.get_config)
        task = asyncio.create_task(detached())
    ready.set()
    await task
    assert reads == [path, path]


@pytest.mark.asyncio
async def test_config_stream_reuses_snapshot_across_yields_without_binding_consumer(tmp_path, monkeypatch):
    from jiuwenswarm.common import config
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

    path = tmp_path / "config.yaml"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    reads = []

    def load(source):
        reads.append(source)
        return {"revision": len(reads), "preferred_language": "en"}

    monkeypatch.setattr(config, "_load_config", load)
    release = asyncio.Event()
    tasks = []

    async def background():
        await release.wait()
        return config.get_config()["revision"]

    async def produce(request):
        tasks.append(asyncio.create_task(background()))
        yield config.get_config()["revision"]
        yield config.get_config()["revision"]

    request = AgentRequest(request_id="stream", session_id="one", params={"mode": "code"})
    stream = JiuWenSwarm.process_message_stream(SimpleNamespace(_process_message_stream=produce), request)
    try:
        assert await anext(stream) == 1
        assert config.get_config()["revision"] == 2
        assert await asyncio.create_task(anext(stream)) == 1
    finally:
        await asyncio.create_task(stream.aclose())
        release.set()
    assert await tasks[0] == 3


def test_projectless_marker_snapshot_observes_restore_and_replacement(tmp_path):
    from jiuwenswarm.common.projectless_workspace import _matches_session_marker

    marker = tmp_path / ".session_id"
    assert not _matches_session_marker(str(tmp_path), "old")
    marker.write_text("old", encoding="utf-8")
    assert _matches_session_marker(str(tmp_path), "old")
    replacement = tmp_path / "new"
    replacement.write_text("new", encoding="utf-8")
    replacement.replace(marker)
    assert not _matches_session_marker(str(tmp_path), "old")
    assert _matches_session_marker(str(tmp_path), "new")


def test_eval_suggestions_skip_config(monkeypatch):
    from jiuwenswarm.agents.harness.common.recommendation import (
        prompt_suggestion,
        switches,
    )

    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    monkeypatch.setattr(switches, "is_prompt_suggestion_enabled", lambda: pytest.fail("unexpected UI lookup"))
    assert prompt_suggestion.consent_epoch() is None


def test_executor_name_unwraps_to_thread_without_arguments():
    import contextvars
    import functools

    from scripts.first_turn_profile import executor_name

    def target(secret):
        return secret

    context = contextvars.copy_context()
    wrapped = functools.partial(context.run, functools.partial(target, "private"))
    assert executor_name(wrapped, ()) == target.__qualname__
    assert executor_name(context.run, (target, "private")) == target.__qualname__


def test_turn_snapshot_does_not_cache_managed_sandbox(tmp_path, monkeypatch):
    import json

    from jiuwenswarm.common import config

    path = tmp_path / "config.yaml"
    path.write_text("sandbox: {type: adx-environment}", encoding="utf-8")
    context = tmp_path / "connection.json"
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setenv("JW_TEST_CONTEXT", str(context))
    monkeypatch.setenv("JIUWENSWARM_AGENTOS_SANDBOX_CONFIG", json.dumps({
        "type": "adx-environment", "managed_connection": {"context_file_env": "JW_TEST_CONTEXT"},
    }))
    with config.turn_config_scope():
        for url in ("https://first.test", "https://second.test"):
            context.write_text(json.dumps({"ingress_url": url}), encoding="utf-8")
            assert config.get_config()["sandbox"]["url"] == url


def test_worker_gc_respects_disabled_and_custom_collectors(monkeypatch):
    from jiuwenswarm.server.worker import main

    changes = []
    collector = SimpleNamespace(
        isenabled=lambda: True, get_threshold=lambda: (700, 10, 10),
        set_threshold=lambda *values: changes.append(values),
    )
    monkeypatch.setattr(main, "gc", collector)
    monkeypatch.setattr(main, "sys", SimpleNamespace(
        implementation=SimpleNamespace(name="cpython"), version_info=(3, 11),
    ))
    main._tune_worker_gc()
    assert changes == [(700, 10, 100)]
    collector.get_threshold = lambda: (700, 10, 11)
    main._tune_worker_gc()
    collector.get_threshold = lambda: (700, 10, 10)
    collector.isenabled = lambda: False
    main._tune_worker_gc()
    collector.isenabled = lambda: True
    main.sys.version_info = (3, 14)
    main._tune_worker_gc()
    assert len(changes) == 1


@pytest.mark.asyncio
async def test_code_project_rail_preloads_overlap_after_registration(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_code import (
        JiuwenSwarmCodeAdapter,
    )

    adapter = JiuwenSwarmCodeAdapter()
    barrier = threading.Barrier(2, timeout=5)
    prepared = []

    def preload(directory):
        barrier.wait()
        prepared.append(directory)

    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    adapter._agent_md_prompt_rail = SimpleNamespace(preload_project=preload)
    adapter._project_memory_rail = SimpleNamespace(preload_project=preload)
    await adapter._prepare_speculative_rails("session", "code", "project")
    assert prepared == ["project", "project"]


def test_fresh_workspace_skips_scans_and_resumed_session_recovers_marker(tmp_path, monkeypatch):
    from jiuwenswarm.common import projectless_workspace as ws

    tasks = tmp_path / "tasks"
    registry = tmp_path / "registry"
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tasks))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(registry))
    monkeypatch.setattr(ws, "_get_session_task_date", lambda sid: "2026-12-13")
    first = ws.get_projectless_task_workspace("old")
    with monkeypatch.context() as scoped:
        scoped.setattr(ws, "_matches_session_marker", lambda *args: pytest.fail("unexpected recovery scan"))
        ws.note_new_session("fresh")
        second = ws.get_projectless_task_workspace("fresh")
        assert second.root_dir.name == "chat-2"
        scoped.setattr(ws.os, "listdir", lambda *args: pytest.fail("expected a cursor hit"))
        ws.note_new_session("next")
        assert ws.get_projectless_task_workspace("next").root_dir.name == "chat-3"
    ws._registry_path("old").unlink()
    assert ws.get_projectless_task_workspace("old") == first
    ws._registry_path("fresh").unlink()
    assert ws.get_projectless_task_workspace("fresh") == second


def test_concurrent_first_bind_uses_same_workspace(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from jiuwenswarm.common import projectless_workspace as ws

    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(tmp_path / "registry"))
    ws.note_new_session("new-session")
    with ThreadPoolExecutor(max_workers=4) as workers:
        roots = list(workers.map(ws.get_projectless_task_workspace, ["new-session"] * 8))
    assert len(set(roots)) == 1


@pytest.mark.asyncio
async def test_worker_collects_only_in_a_quiet_gap(monkeypatch):
    from jiuwenswarm.server.worker import main
    from jiuwenswarm.server.worker.dispatcher import WorkerDispatcher

    collected = []
    fake_gc = SimpleNamespace(
        isenabled=lambda: True, get_threshold=lambda: (700, 10, 100),
        get_count=lambda: (0, 0, 31), collect=collected.append,
    )
    monkeypatch.setattr(main, "gc", fake_gc)
    dispatcher = WorkerDispatcher(SimpleNamespace())
    dispatcher.idle_maintenance = main._collect_idle_cycles
    dispatcher._maintain_if_idle()
    assert collected == [2]
    fake_gc.get_count = lambda: (0, 0, 2)
    dispatcher._maintain_if_idle()
    fake_gc.get_count = lambda: (0, 0, 31)
    blocker = asyncio.Event()
    dispatcher._spawn(blocker.wait(), 1)
    dispatcher._maintain_if_idle()
    blocker.set()
    await asyncio.gather(*dispatcher._tasks)
    timer = dispatcher._idle_timer
    assert timer is not None
    dispatcher._spawn(asyncio.sleep(0), 1)
    assert timer.cancelled()
    await asyncio.gather(*dispatcher._tasks)
    dispatcher._cancel_idle_timer()
    dispatcher._draining = True
    dispatcher._maintain_if_idle()
    assert collected == [2]


def test_stream_inherits_validated_admission_read_but_has_independent_lifetime(tmp_path, monkeypatch):
    from jiuwenswarm.common import config

    path = tmp_path / "config.yaml"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "get_config_file", lambda: path)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    reads = []
    monkeypatch.setattr(config, "_load_config", lambda source: reads.append(source) or {"nested": [1]})
    with config.turn_config_scope():
        config.get_config()["nested"].append(2)
        stream = config.TurnConfigSnapshot.for_stream()
        with stream.bind():
            assert config.get_config()["nested"] == [1]
        stream.close()
        assert config.get_config()["nested"] == [1]
        assert reads == [path]


def test_binding_snapshot_observes_replacement_and_preserves_private_values(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import project_store as store

    path = tmp_path / "projects.json"
    path.write_text("first", encoding="utf-8")
    monkeypatch.setattr(store, "_projects_file", lambda: path)
    calls = []

    def load(project_id, *, cache_bust):
        assert cache_bust
        calls.append(project_id)
        return {"value": path.read_text(encoding="utf-8")}

    monkeypatch.setattr(store, "get_project_by_id", load)
    with store.project_binding_scope():
        store.get_binding_project("p")["value"] = "mutated"
        assert store.get_binding_project("p")["value"] == "first"
        replacement = tmp_path / "next"
        replacement.write_text("second", encoding="utf-8")
        replacement.replace(path)
        assert store.get_binding_project("p")["value"] == "second"
    assert store.get_binding_project("p")["value"] == "second"
    assert calls == ["p"] * 3


def test_symphony_validation_reuses_only_equal_sections(monkeypatch):
    from jiuwenswarm.common import config, symphony_config

    calls = []
    monkeypatch.setattr(config, "_validated_symphony", None)
    monkeypatch.setattr(symphony_config, "load_symphony_config", lambda data: calls.append(data))
    config._validate_symphony({"symphony": {}})
    config._validate_symphony({"symphony": {}})
    config._validate_symphony({"symphony": {"retrieval": {"enabled": True}}})
    assert len(calls) == 2
