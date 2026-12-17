"""Shutdown order: the websocket drain must finish before its dependencies go."""

from types import SimpleNamespace

import pytest

from jiuwenswarm.server.worker import execution_host as execution_host_module
from jiuwenswarm.server.worker.execution_host import WorkerExecutionHost


class _Recorder:
    def __init__(self):
        self.events = []
        self.websocket_deadlines = []

    def add(self, name):
        self.events.append(name)

    def index(self, name):
        assert name in self.events, f"{name} never ran; order={self.events}"
        return self.events.index(name)

    async def async_add(self, name):
        self.add(name)


def _bare_host(recorder):
    host = object.__new__(WorkerExecutionHost)
    host._server = SimpleNamespace(close=lambda: recorder.add("server.close"))
    host._checkpointer_warmup_task = None
    host._memory_warmup_task = None
    host._team_recovery_service = None
    host._preparation_registry = None
    host._sandbox_start_task = None
    host._diagnosis_host = None
    host._asset_start_task = None
    host._asset_publish_api = None
    host._archive_service = None
    host._tokenizer_warmup_tasks = set()
    host._session_message_service = SimpleNamespace(
        stop=lambda: recorder.async_add("session.stop")
    )
    host._jiuwenmate_web_instance = None
    host._heartbeat_runtime = SimpleNamespace(
        stop=lambda: recorder.async_add("heartbeat.stop")
    )
    host._team_session_reconcile_task = None
    host._mcp_prewarm_task = None
    host._login_credential_refresh_task = None
    host._image_modality_refresh_task = None
    host._runtime_services_started = True
    host._jiuwenbox_runner_instance = None
    host._runtime = SimpleNamespace(
        close=lambda: recorder.async_add("runtime.close"), closed=True
    )

    async def _stop_recommendation_host():
        recorder.add("recommendation.stop")

    async def _close_background_tasks():
        recorder.add("background.stop")

    async def _close_persistent_group_fanout():
        recorder.add("group_fanout.stop")

    async def _stop_scheduler():
        recorder.add("scheduler.stop")

    async def _suspend_kv_cache():
        recorder.add("kv_cache.suspend")

    host._stop_recommendation_host = _stop_recommendation_host
    host._close_background_tasks = _close_background_tasks
    host._close_persistent_group_fanout = _close_persistent_group_fanout
    host._stop_scheduler = _stop_scheduler
    host._suspend_kv_cache = _suspend_kv_cache
    return host


def _patch_dependencies(monkeypatch, recorder):
    from jiuwenswarm.agents.harness.common.recommendation import prompt_suggestion
    from jiuwenswarm.server.runtime import managed_memory_http, memory_portal
    from jiuwenswarm.server.runtime.marketplace import hub_catalog_cache
    from jiuwenswarm.server.worker import websocket_drain
    from jiuwenswarm.runtime.symphony import service as symphony_service

    monkeypatch.setattr(
        websocket_drain,
        "close_for_drain",
        lambda server: (recorder.add("close_for_drain"), True)[1],
    )

    async def _drain(server, *, deadline):
        rec = recorder
        rec.add("drain")
        rec.websocket_deadlines.append(deadline)

    monkeypatch.setattr(websocket_drain, "drain_server", _drain)

    async def _wait_closed(server, *, deadline):
        if recorder.websocket_deadlines:
            assert deadline == recorder.websocket_deadlines[-1]
        recorder.websocket_deadlines.append(deadline)
        recorder.add("wait_closed")

    monkeypatch.setattr(websocket_drain, "wait_closed", _wait_closed)
    monkeypatch.setattr(
        execution_host_module,
        "close_client_attachments",
        lambda: recorder.add("attachments.close"),
    )

    async def _close_memory_portal():
        recorder.add("memory_portal.close")

    monkeypatch.setattr(
        memory_portal, "close_memory_portal_services", _close_memory_portal
    )
    monkeypatch.setattr(
        prompt_suggestion,
        "forks",
        SimpleNamespace(shutdown=lambda: recorder.async_add("forks.shutdown")),
    )

    async def _close_hub_catalog_cache():
        recorder.add("hub_catalog.close")

    monkeypatch.setattr(
        hub_catalog_cache, "close_hub_catalog_cache", _close_hub_catalog_cache
    )
    monkeypatch.setattr(
        managed_memory_http,
        "managed_memory_http",
        SimpleNamespace(stop=lambda: recorder.add("managed_memory.stop")),
    )
    monkeypatch.setattr(
        symphony_service,
        "get_swarm_symphony_service",
        lambda: SimpleNamespace(close=lambda: recorder.async_add("symphony.close")),
    )


@pytest.mark.asyncio
async def test_drain_runs_before_dependencies_are_torn_down(monkeypatch):
    recorder = _Recorder()
    host = _bare_host(recorder)
    _patch_dependencies(monkeypatch, recorder)

    await host._stop_main_services()

    assert recorder.index("close_for_drain") < recorder.index("drain")
    # The whole point of the fix: the drain window keeps every service an
    # in-flight turn may still touch alive.
    for teardown in (
        "attachments.close",
        "memory_portal.close",
        "background.stop",
        "forks.shutdown",
        "session.stop",
        "scheduler.stop",
        "runtime.close",
    ):
        assert recorder.index("drain") < recorder.index(teardown), recorder.events
    # The listener is still closed only after the drain, once.
    assert recorder.index("drain") < recorder.index("server.close")
    assert recorder.events.count("wait_closed") == 1
    assert recorder.events.count("drain") == 1


@pytest.mark.asyncio
async def test_drain_is_skipped_when_the_listener_was_already_closed(monkeypatch):
    recorder = _Recorder()
    host = _bare_host(recorder)
    _patch_dependencies(monkeypatch, recorder)
    from jiuwenswarm.server.worker import websocket_drain

    monkeypatch.setattr(websocket_drain, "close_for_drain", lambda server: False)

    await host._stop_main_services()

    assert "drain" not in recorder.events
    assert "memory_portal.close" in recorder.events
