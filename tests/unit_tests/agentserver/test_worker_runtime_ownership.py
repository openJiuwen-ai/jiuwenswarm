# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Constructed Worker ownership survives startup failures and orderly shutdown."""

import asyncio
import gc
import inspect
import logging
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.server.ipc.startup import startup_acceptance
from jiuwenswarm.server.runtime import memory_local_service
from jiuwenswarm.server.runtime.memory_local_service import LocalMemoryServiceOwner
from jiuwenswarm.server.worker import capabilities, lifecycle, runtime_host, service
from jiuwenswarm.server.worker.lifecycle import WorkerRuntime
from jiuwenswarm.server.worker.runtime_bootstrap import bind_runtime_signals


@pytest.mark.asyncio
async def test_stopped_owner_rejects_and_closes_notification_coroutine():
    runtime = WorkerRuntime(server=object(), stop_event=asyncio.Event())
    runtime.stop_event.set()
    invoked = []

    async def notification():
        invoked.append(True)

    coroutine = notification()
    with pytest.raises(RuntimeError, match="Runtime is stopping"):
        runtime.spawn(coroutine, name="late-notification")

    assert inspect.getcoroutinestate(coroutine) == inspect.CORO_CLOSED
    assert invoked == []
    assert runtime.background_tasks == set()


@pytest.mark.asyncio
async def test_failed_notification_is_logged_and_retrieved_before_owner_discards_it(monkeypatch, caplog):
    runtime = WorkerRuntime(server=object(), stop_event=asyncio.Event())
    loop = asyncio.get_running_loop()
    old_handler = loop.get_exception_handler()
    unhandled = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    monkeypatch.setattr(runtime_host.logger, "handlers", [caplog.handler])
    completed = loop.create_future()

    async def notification():
        raise OSError("delivery failed")

    try:
        with caplog.at_level(logging.WARNING, logger=runtime_host.__name__):
            task = runtime.spawn(notification(), name="failed-notification")
            # Waiting on a separate completion future deliberately does not
            # retrieve the Task exception on behalf of its Runtime owner.
            task.add_done_callback(lambda _task: completed.set_result(None))
            await asyncio.wait_for(completed, 1)
            assert task.done()
            assert runtime.background_tasks == set()
            assert "background task failed-notification failed: delivery failed" in caplog.text
            del task
            gc.collect()
            await asyncio.sleep(0)
            assert unhandled == []
    finally:
        loop.set_exception_handler(old_handler)


@pytest.mark.asyncio
async def test_delayed_zen_callback_and_teammate_factory_cannot_restart_stopped_owner(monkeypatch):
    from jiuwenswarm.common import config

    factories = {}
    callbacks = []

    def register(name, factory, *, imports):
        factories[name] = factory

    registry = SimpleNamespace(register=register, start=lambda _name: None)
    server = SimpleNamespace(
        _preparation_registry=registry, reset_model_cache=Mock(), send_push=AsyncMock(),
    )
    runtime = WorkerRuntime(server=server, stop_event=asyncio.Event())
    spawn = Mock(wraps=runtime.spawn)
    teammate = Mock()
    monkeypatch.setattr(runtime, "spawn", spawn)
    monkeypatch.setattr(config, "get_config", lambda: {})
    monkeypatch.setattr(capabilities, "_spawn_teammate_bootstrap", teammate)
    monkeypatch.setitem(sys.modules, "jiuwenswarm.server.runtime.opencode_zen", SimpleNamespace(
        register_models_ready_callback=callbacks.append, set_main_event_loop=Mock(),
        warm_zen_free_models=AsyncMock(return_value=True),
    ))

    await capabilities.start_optional_preparation(
        runtime, SimpleNamespace(degraded=Mock()), SimpleNamespace(stage=Mock()),
    )
    assert await factories["zen"]() is True
    assert len(callbacks) == 1
    callbacks[0]()
    server.reset_model_cache.assert_called_once_with()
    spawn.assert_called_once()
    await asyncio.gather(*runtime.background_tasks)
    server.send_push.assert_awaited_once()

    server.reset_model_cache.reset_mock()
    server.send_push.reset_mock()
    spawn.reset_mock()
    runtime.stop_event.set()
    callbacks[0]()
    await factories["teammate"]()

    server.reset_model_cache.assert_not_called()
    server.send_push.assert_not_called()
    spawn.assert_not_called()
    teammate.assert_not_called()
    assert runtime.teammate_task is None
    assert runtime.background_tasks == set()


@pytest.mark.parametrize("defaults_to_web_work", [False, True])
@pytest.mark.asyncio
async def test_optional_preparation_only_prewarms_default_web_work(defaults_to_web_work):
    minimum_ready = asyncio.Event()
    waiting_for_ready = asyncio.Event()

    async def wait_minimum_ready():
        waiting_for_ready.set()
        await minimum_ready.wait()

    registry = SimpleNamespace(
        register=Mock(), start=Mock(return_value=None), wait_minimum_ready=wait_minimum_ready,
    )
    manager = SimpleNamespace(
        warm_pool=SimpleNamespace(defaults_to_web_work=defaults_to_web_work),
        sync_prewarm_channels=AsyncMock(),
    )
    server = SimpleNamespace(_preparation_registry=registry, get_agent_manager=lambda: manager)
    runtime = WorkerRuntime(server=server, stop_event=asyncio.Event())

    await capabilities.start_optional_preparation(
        runtime, SimpleNamespace(degraded=Mock()), SimpleNamespace(stage=Mock()),
    )

    if not defaults_to_web_work:
        assert runtime.background_tasks == set()
        manager.sync_prewarm_channels.assert_not_awaited()
        return

    task_names = {task.get_name() for task in runtime.background_tasks}
    assert task_names == {"shell-capabilities-prewarm", "session-pool-prewarm"}
    try:
        await asyncio.wait_for(waiting_for_ready.wait(), timeout=1)
    finally:
        minimum_ready.set()
    await asyncio.gather(*runtime.background_tasks)
    manager.sync_prewarm_channels.assert_awaited_once_with(["web"])


@pytest.mark.parametrize("legacy", [False, True])
def test_readiness_hooks_preserve_base_and_execution_boundaries_for_compatible_servers(legacy):
    hooks = {}
    signals = SimpleNamespace(
        runtime_base_ready=Mock(), agent_ready=Mock(), warmup_retry=Mock(), failed=Mock(),
        capabilities=Mock(), execution_min_ready=Mock(),
    )

    def bind_current(*, on_ready, on_warmup_retry, on_failed,
                     on_capabilities, on_execution_min_ready):
        hooks.update(on_ready=on_ready, on_warmup_retry=on_warmup_retry, on_failed=on_failed,
                     on_capabilities=on_capabilities, on_execution_min_ready=on_execution_min_ready)

    def bind_legacy(*, on_ready, on_warmup_retry, on_failed):
        hooks.update(on_ready=on_ready, on_warmup_retry=on_warmup_retry, on_failed=on_failed)

    server = SimpleNamespace(set_runtime_lifecycle_hooks=bind_legacy if legacy else bind_current)
    bind_runtime_signals(server, signals)

    hooks["on_ready"]()
    signals.runtime_base_ready.assert_called_once_with()
    signals.agent_ready.assert_not_called()
    signals.execution_min_ready.assert_not_called()
    hooks["on_warmup_retry"]("retry")
    signals.warmup_retry.assert_called_once_with("retry")
    hooks["on_failed"]("startup failed")
    signals.failed.assert_called_once_with("startup failed")
    if not legacy:
        readiness = {"image": "pending"}
        hooks["on_capabilities"](readiness, False)
        signals.capabilities.assert_called_once_with(readiness, fully_warm=False)
        signals.execution_min_ready.assert_not_called()
        hooks["on_execution_min_ready"]()
        signals.execution_min_ready.assert_called_once_with()


@pytest.fixture
def shutdown_resources(monkeypatch):
    """Observe resource barriers without closing process-wide stores or kernel."""
    events = []
    outcomes = {"history": True, "metadata": True}
    flush_barrier = threading.Barrier(2, timeout=2)

    async def unbind():
        events.append("unbind")

    def flush(name, timeout):
        assert timeout > 0
        events.append(name + ".begin")
        # Neither writer barrier may serialize behind the other one.
        flush_barrier.wait()
        events.append(name + ".done")
        return outcomes[name]

    async def close_kv():
        events.append("kv.close")

    async def close_kernel():
        events.append("kernel.close")

    modules = {
        "jiuwenswarm.server.runtime.agent_adapter.request_completion": SimpleNamespace(
            drain_completion_announcements=AsyncMock(),
        ),
        "jiuwenswarm.observability.gateway_hints": SimpleNamespace(
            trajectory_gateway_hint_bridge=SimpleNamespace(unbind=unbind),
        ),
        "jiuwenswarm.server.runtime.session.session_history": SimpleNamespace(
            flush_pending_writes=lambda timeout: flush("history", timeout),
        ),
        "jiuwenswarm.server.runtime.session.session_metadata": SimpleNamespace(
            flush_pending_writes=lambda timeout: flush("metadata", timeout),
        ),
        "jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_owner": SimpleNamespace(
            get_kv_cache_application_owner=lambda: SimpleNamespace(close=close_kv),
        ),
        "jiuwenswarm.agents.harness.team.team_manager": SimpleNamespace(
            shutdown_team_observability=lambda: events.append("team.close"),
        ),
        "jiuwenswarm.agents.harness.agent_observability": SimpleNamespace(
            shutdown_agent_observability=lambda: events.append("agent.close"),
        ),
        "jiuwenswarm.runtime.kernel": SimpleNamespace(
            process_kernel=lambda: SimpleNamespace(close=close_kernel),
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return SimpleNamespace(events=events, outcomes=outcomes)


@pytest.mark.asyncio
async def test_shutdown_cancels_owned_tasks_before_server_and_joins_persistence(shutdown_resources):
    resources = shutdown_resources
    tasks = {}

    async def background(name):
        try:
            await asyncio.Event().wait()
        finally:
            resources.events.append(name + ".cancelled")

    for name in ("image", "teammate", "zen"):
        tasks[name] = asyncio.create_task(background(name))
    await asyncio.sleep(0)

    async def stop_server():
        assert all(task.done() for task in tasks.values())
        resources.events.append("server.stop")

    runtime = WorkerRuntime(
        server=SimpleNamespace(stop=stop_server), stop_event=asyncio.Event(),
        image_task=tasks["image"],
        teammate_task=tasks["teammate"], zen_task=tasks["zen"],
    )
    tasks["notification"] = runtime.spawn(background("notification"), name="notification-test")
    await asyncio.sleep(0)
    try:
        await runtime.shutdown()
        assert runtime.stop_event.is_set()
        assert all(task.cancelled() for task in tasks.values())
        events = resources.events
        assert events.index("unbind") < events.index("server.stop")
        for name in ("history", "metadata"):
            assert events.index("server.stop") < events.index(name + ".begin")
            assert events.index(name + ".done") < events.index("kv.close")
        assert events[-4:] == ["kv.close", "team.close", "agent.close", "kernel.close"]
    finally:
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_writer", ["history", "metadata"])
async def test_shutdown_reports_incomplete_persistence_before_releasing_stores(
    shutdown_resources, failed_writer,
):
    resources = shutdown_resources
    resources.outcomes[failed_writer] = False

    async def stop_server():
        resources.events.append("server.stop")

    runtime = WorkerRuntime(server=SimpleNamespace(stop=stop_server), stop_event=asyncio.Event())
    with pytest.raises(RuntimeError, match="persistence barrier did not complete"):
        await runtime.shutdown()

    assert "history.done" in resources.events and "metadata.done" in resources.events
    assert "kv.close" not in resources.events
    assert "kernel.close" not in resources.events


@pytest.mark.asyncio
async def test_shutdown_owns_image_waiter_without_cancelling_server_owned_refresh(shutdown_resources):
    entered = asyncio.Event()

    async def refresh():
        entered.set()
        await asyncio.Event().wait()

    underlying = asyncio.create_task(refresh())

    async def await_refresh():
        await asyncio.shield(underlying)

    waiter = asyncio.create_task(await_refresh())
    await entered.wait()
    await asyncio.sleep(0)

    async def stop_server():
        assert waiter.cancelled()
        assert not underlying.done(), "server retains refresh ownership until its own stop"
        underlying.cancel()
        await asyncio.gather(underlying, return_exceptions=True)
        shutdown_resources.events.append("server.stop")

    runtime = WorkerRuntime(
        server=SimpleNamespace(stop=stop_server), stop_event=asyncio.Event(), image_task=waiter,
    )
    try:
        await runtime.shutdown()
        assert waiter.cancelled() and underlying.cancelled()
    finally:
        waiter.cancel()
        underlying.cancel()
        await asyncio.gather(waiter, underlying, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("startup_fails", [False, True])
async def test_service_keeps_same_constructed_owner_for_optional_tasks_and_failed_cleanup(
    monkeypatch, shutdown_resources, startup_fails,
):
    loaded = {}
    owners = []
    task_entered = asyncio.Event()
    task_cancelled = asyncio.Event()
    startup_error = OSError("optional factory failed after creating its task")

    async def background():
        task_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            task_cancelled.set()

    async def stop_server():
        assert task_cancelled.is_set()
        shutdown_resources.events.append("server.stop")

    server = SimpleNamespace(start=AsyncMock(), stop=stop_server)

    async def construct(_host, _port, *, on_constructed, telemetry):
        await on_constructed(server)
        return server

    async def start_optional(runtime, _signals, _measurements):
        assert loaded["runtime"] is runtime
        owners.append(runtime)
        runtime.image_task = asyncio.create_task(background())
        await task_entered.wait()
        if startup_fails:
            raise startup_error

    async def wait_for_stop(stop_event):
        await stop_event.wait()

    manager = SimpleNamespace(active_packages=lambda: ())
    install_extensions = AsyncMock(return_value=SimpleNamespace(manager=manager))

    monkeypatch.setitem(sys.modules, "jiuwenswarm.extensions_v2.assembly", SimpleNamespace(
        install_extensions=install_extensions, shutdown_extensions=AsyncMock(),
    ))
    monkeypatch.setitem(sys.modules, "jiuwenswarm.agents.swarm.group_org_recovery", SimpleNamespace(
        recovery_loop=wait_for_stop,
    ))
    monkeypatch.setattr(lifecycle.runtime_backend, "preload_runtime_backend", lambda: None)
    monkeypatch.setattr(lifecycle.runtime_bootstrap, "construct_runtime_server", construct)
    monkeypatch.setattr(lifecycle.runtime_bootstrap, "bind_runtime_signals", lambda *_args: None)
    monkeypatch.setattr(lifecycle.telemetry, "install_runtime_observability", lambda _server: None)
    monkeypatch.setattr(lifecycle.capabilities, "start_optional_preparation", start_optional)
    signals = SimpleNamespace(failed=Mock())
    dispatcher = SimpleNamespace(bind_runtime=AsyncMock(), mark_failed=AsyncMock())
    loader = asyncio.create_task(service._load_runtime(
        "127.0.0.1", 18000, signals, dispatcher, loaded,
    ))
    try:
        if startup_fails:
            with pytest.raises(OSError, match="optional factory failed") as caught:
                await loader
            assert caught.value is startup_error
            signals.failed.assert_called_once_with(str(startup_error))
            dispatcher.mark_failed.assert_awaited_once_with(str(startup_error))
        else:
            assert await loader is owners[0]
            signals.failed.assert_not_called()
            dispatcher.mark_failed.assert_not_awaited()

        owner = await service._runtime_for_shutdown(loader, loaded, timeout=1)
        assert owner is loaded["runtime"] is owners[0]
        assert owner.server is server
        install_extensions.assert_awaited_once_with(server)
        assert not owner.image_task.done()
        dispatcher.bind_runtime.assert_awaited_once_with(server)
        server.start.assert_awaited_once_with(bind_transport=False)

        await owner.shutdown()
        assert owner.image_task.cancelled()
        assert task_cancelled.is_set()
    finally:
        if owners:
            task = owners[0].image_task
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if not loader.done():
            loader.cancel()
            await asyncio.gather(loader, return_exceptions=True)


@pytest.mark.asyncio
async def test_cancelled_startup_is_retained_until_worker_close(tmp_path, monkeypatch):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    stopping = threading.Event()
    home = SimpleNamespace(service_config=tmp_path / "service.yaml")
    home.service_config.write_text("{}", encoding="utf-8")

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

    monkeypatch.setattr(memory_local_service, "_load_local_service", lambda: Service)
    monkeypatch.setattr(memory_local_service, "resolve_local_memory_home", lambda settings: home)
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
def local_child(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.memory import local_connection

    home = SimpleNamespace(root=tmp_path, service_config=tmp_path / "service.yaml", run_dir=tmp_path / "run")
    home.service_config.write_text("{}", encoding="utf-8")
    child = Mock(instance=None, home=home)
    child.closed_status.return_value = None
    child.force_stop.return_value = {"state": "killed"}
    monkeypatch.setattr(memory_local_service, "_load_local_service", lambda: Mock(return_value=child))
    monkeypatch.setattr(memory_local_service, "resolve_local_memory_home", lambda settings: home)
    monkeypatch.setattr(local_connection, "ensure_local_memory_connection", lambda *a, **kw: {"install_id": "test"})
    monkeypatch.setattr(local_connection, "sync_local_memory_default_model", lambda *a, **kw: None)
    return child


@pytest.mark.asyncio
async def test_local_timeout_reaps_child_once(local_child):
    loop_thread = threading.get_ident()

    def forced():
        assert threading.get_ident() != loop_thread
        local_child.request_stop.assert_called_once()
        return {"state": "killed"}

    local_child.force_stop.side_effect = forced
    owner = LocalMemoryServiceOwner()
    await owner.prepare({}, {"managed": True})
    await owner.close(timeout=0.01)
    await owner.close()
    local_child.request_stop.assert_called_once()
    local_child.force_stop.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["drain", "load", "cancelled"])
async def test_worker_exit_reaps_local_child_when_runtime_shutdown_is_skipped(monkeypatch, failure, local_child):
    owner = LocalMemoryServiceOwner()
    await owner.prepare({}, {"managed": True})
    monkeypatch.setattr(memory_local_service, "local_memory_service", owner)
    source = SimpleNamespace(start=AsyncMock(), accept=AsyncMock(side_effect=asyncio.CancelledError), close=AsyncMock())
    monkeypatch.setattr(service, "_reap_owned_subprocesses", Mock())
    drain = AsyncMock(return_value=True)
    monkeypatch.setattr(service.WorkerDispatcher, "drain", drain)
    if failure == "drain":
        drain.side_effect = RuntimeError("drain failed")
    elif failure == "cancelled":
        drain.side_effect = asyncio.CancelledError
    else:
        monkeypatch.setattr(service, "_runtime_for_shutdown", AsyncMock(return_value=None))
    worker = service.serve_worker("unused", host="127.0.0.1", port=0, code_identity_value="test", session_source=source)
    if failure == "load":
        await worker
    else:
        with pytest.raises(RuntimeError if failure == "drain" else asyncio.CancelledError):
            await worker
    local_child.request_stop.assert_called_once()
    local_child.force_stop.assert_called_once()
    source.close.assert_awaited()


@pytest.mark.asyncio
async def test_worker_deadline_before_shutdown_event(local_child):
    owner = LocalMemoryServiceOwner()
    await owner.prepare({}, {"managed": True})
    owner.force_stop()
    owner.force_stop()
    await owner.close()
    local_child.request_stop.assert_called_once()
    local_child.force_stop.assert_called_once()
    with pytest.raises(RuntimeError, match="stopping"):
        await owner.prepare({}, {"managed": True})


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_fails", [False, True])
async def test_cancel_during_local_force_stop_preserves_fatal_exit(monkeypatch, stop_fails):
    incoming = asyncio.Queue()
    loop = asyncio.get_running_loop()
    stopping = asyncio.Event()
    release = threading.Event()
    fatal = service.WorkerForceExit("dispatch still running")
    trace = Mock()
    beat = service.LoopBeat()
    close_tracking = Mock(wraps=beat.close_tracking)
    monkeypatch.setattr(beat, "close_tracking", close_tracking)
    monkeypatch.setattr(service, "LoopBeat", lambda: beat)
    monkeypatch.setattr(service, "_trace_lifecycle", lambda state: trace)
    monkeypatch.setattr(service, "_load_runtime", AsyncMock())
    monkeypatch.setattr(service, "_close_worker", AsyncMock(side_effect=fatal))

    async def send(frame):
        if frame["kind"] == "hello":
            await incoming.put(startup_acceptance(frame))
            await incoming.put({"kind": "shutdown"})

    def stop():
        loop.call_soon_threadsafe(stopping.set)
        assert release.wait(5)
        if stop_fails:
            raise OSError("Local stop failed")

    force_stop = Mock(side_effect=stop)
    monkeypatch.setattr(memory_local_service.local_memory_service, "force_stop", force_stop)
    conn = SimpleNamespace(send=send, recv=incoming.get, close=AsyncMock())
    source = SimpleNamespace(start=AsyncMock(), accept=AsyncMock(return_value=conn), close=AsyncMock(), generation=1)
    worker = asyncio.create_task(service.serve_worker(
        "", host="127.0.0.1", port=0, session_source=source, code_identity_value="test",
    ))
    try:
        await asyncio.wait_for(stopping.wait(), timeout=5)
        worker.cancel()
        await asyncio.sleep(0)
        assert not worker.done()
        close_tracking.assert_not_called()
    finally:
        release.set()
        await asyncio.gather(worker, return_exceptions=True)

    assert worker.exception() is fatal
    force_stop.assert_called_once_with()
    close_tracking.assert_called_once_with()
    conn.close.assert_awaited_once_with()
    source.close.assert_awaited_once_with()
    trace.shutdown_runtime_trace.assert_called_once()
    assert trace.shutdown_runtime_trace.call_args.kwargs["reason_code"] == "dispatch_stuck"


@pytest.mark.asyncio
async def test_server_end_waits_before_withdrawing_bus(monkeypatch):
    bus = ExtensionEventBus()
    host = SimpleNamespace(webui=SimpleNamespace(register_event_types=Mock()), state_reader=None)
    register_types, _ = assembly._host_registrations(host, None)
    register_types(bus)
    entered, release = asyncio.Event(), asyncio.Event()
    order = []

    async def handle(event, ops, next_handler):
        order.append("entered")
        entered.set()
        await release.wait()
        order.append("finished")
        return await next_handler(event)

    bus.register_event_handler("server.end", handle, {}, HandlerLevel.USER)
    await bus.trigger(Event("ops.build", None))
    manager = SimpleNamespace(shutdown=AsyncMock(side_effect=lambda: order.append("manager")))
    state = SimpleNamespace(
        bus=bus, manager=manager, authorization=SimpleNamespace(close=Mock()),
        measurement=SimpleNamespace(close=AsyncMock()), compact=SimpleNamespace(close=AsyncMock()),
        webui=SimpleNamespace(stop_state_refresh=AsyncMock(), shutdown=AsyncMock()),
    )
    monkeypatch.setattr(assembly, "_ASSEMBLY", state)
    monkeypatch.setattr(assembly, "_LOCAL_CLI", None)
    monkeypatch.setattr(assembly, "_publish_extension_bus", lambda _: order.append("withdraw"))
    task = asyncio.create_task(assembly.shutdown_extensions())
    await asyncio.wait_for(entered.wait(), 2)
    assert order == ["entered"]
    release.set()
    await asyncio.wait_for(task, 2)
    assert order == ["entered", "finished", "withdraw", "manager"]


@pytest.mark.asyncio
async def test_early_worker_cleanup_failure_still_notifies_extensions(monkeypatch):
    stop = AsyncMock()
    monkeypatch.setattr(assembly, "shutdown_extensions", stop)
    owner = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(memory_local_service, "local_memory_service", owner)
    runtime = WorkerRuntime(
        server=SimpleNamespace(stop=AsyncMock()), stop_event=asyncio.Event(),
        profile_prewarmer=SimpleNamespace(close=AsyncMock(side_effect=OSError("failed"))),
    )
    with pytest.raises(OSError, match="failed"):
        await runtime.shutdown()
    stop.assert_awaited_once()
    owner.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_external_connection_never_acquires_service_ownership(tmp_path, monkeypatch):
    pytest.importorskip("jiuwen_memory_entry.local", reason="Local is optional in HTTP-only builds")
    from jiuwen_memory_entry.local import swarm
    from jiuwenswarm.agents.harness.common.memory import local_connection

    constructor = Mock()
    monkeypatch.setattr(swarm, "SwarmLocalService", constructor)
    monkeypatch.setattr(local_connection, "ensure_local_memory_connection", lambda *a, **k: {"install_id": "external"})
    monkeypatch.setattr(local_connection, "sync_local_memory_default_model", lambda *a, **k: None)
    owner = LocalMemoryServiceOwner()
    result = await owner.prepare({}, {"home": str(tmp_path), "managed": False})
    await owner.close()
    assert result["install_id"] == "external"
    constructor.assert_not_called()
