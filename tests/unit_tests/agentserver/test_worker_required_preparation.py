"""Required code/configuration overlap while consumers retain a joined barrier."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.team_controller import LazyTeamExecutionController
from jiuwenswarm.server.worker import early_import, runtime_backend, runtime_bootstrap
from jiuwenswarm.server.worker.telemetry import StartupTelemetry


@pytest.mark.asyncio
@pytest.mark.parametrize("prestarted_sdk", [False, True])
async def test_required_configuration_and_sdk_import_overlap_before_runtime_patches(monkeypatch, prestarted_sdk):
    barrier = threading.Barrier(2, timeout=2)
    complete = []

    def prepare(name):
        barrier.wait()
        complete.append(name)

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "1")
    monkeypatch.setattr(runtime_backend, "_prepare_worker_configuration", lambda: prepare("config"))
    monkeypatch.setattr(runtime_backend, "_preload_sdk_execution_modules", lambda: prepare("sdk"))
    ticket = SimpleNamespace(wait=lambda: prepare("sdk")) if prestarted_sdk else None
    monkeypatch.setattr(early_import, "current_import_ticket", lambda: ticket)

    def apply_after_join():
        assert set(complete) == {"config", "sdk"}

    monkeypatch.setattr(runtime_backend, "_configure_openjiuwen_logging", apply_after_join)
    monkeypatch.setattr(runtime_backend, "_apply_runtime_entry_patches", apply_after_join)
    await asyncio.to_thread(runtime_backend.preload_runtime_backend)


def test_dirty_description_layout_is_cleaned_even_with_parent_workspace_marker(monkeypatch):
    from jiuwenswarm.common import utils
    from jiuwenswarm.server.worker import early_import

    calls = []
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "1")
    monkeypatch.setattr(early_import, "current_import_ticket", lambda: None)
    monkeypatch.setattr(early_import, "_clean_description_layout", lambda: False)
    monkeypatch.setattr(utils, "cleanup_stale_openjiuwen_descs", lambda: calls.append("cleanup"))
    monkeypatch.setattr(runtime_backend, "_prepare_worker_configuration", lambda: None)

    def load_sdk():
        assert calls == ["cleanup"]
        calls.append("sdk")

    monkeypatch.setattr(runtime_backend, "_preload_sdk_execution_modules", load_sdk)
    monkeypatch.setattr(runtime_backend, "_configure_openjiuwen_logging", lambda: None)
    monkeypatch.setattr(runtime_backend, "_apply_runtime_entry_patches", lambda: None)
    runtime_backend.preload_runtime_backend()
    assert calls == ["cleanup", "sdk"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_stage", ["configuration", "sdk"])
@pytest.mark.parametrize("prestarted_sdk", [False, True])
async def test_required_preparation_failure_prevents_runtime_consumers(monkeypatch, failed_stage, prestarted_sdk):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "1")

    def fail():
        raise ValueError("invalid model migration")

    monkeypatch.setattr(runtime_backend, "_prepare_worker_configuration",
                        fail if failed_stage == "configuration" else lambda: None)
    monkeypatch.setattr(runtime_backend, "_preload_sdk_execution_modules",
                        fail if failed_stage == "sdk" else lambda: None)
    ticket = SimpleNamespace(wait=fail if failed_stage == "sdk" else lambda: None) if prestarted_sdk else None
    monkeypatch.setattr(early_import, "current_import_ticket", lambda: ticket)
    monkeypatch.setattr(runtime_backend, "_configure_openjiuwen_logging",
                        lambda: pytest.fail("configuration did not become usable"))
    monkeypatch.setattr(runtime_backend, "_apply_runtime_entry_patches",
                        lambda: pytest.fail("configuration did not become usable"))
    with pytest.raises(ValueError, match="invalid model migration"):
        await asyncio.to_thread(runtime_backend.preload_runtime_backend)


@pytest.mark.asyncio
async def test_successful_construction_retains_cleanup_owner_when_parallel_extensions_fail(
    monkeypatch, worker_callback_framework, clean_extension_registry,
):
    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from jiuwenswarm.server.worker import execution_host
    from jiuwenswarm.server.worker import service

    loop = asyncio.get_running_loop()
    constructed = asyncio.Event()
    server = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())

    class ExtensionLoadError(OSError):
        code = "EXTENSION_LOAD_FAILED"

    extension_error = ExtensionLoadError("extension directory cannot be read")

    def construct(**kwargs):
        assert kwargs == {"host": "127.0.0.1", "port": 18000}
        loop.call_soon_threadsafe(constructed.set)
        return server

    async def load_extensions(self, *, include_transport_extensions):
        assert include_transport_extensions is False
        await constructed.wait()
        raise extension_error

    monkeypatch.setattr(runtime_backend, "preload_runtime_backend", lambda: None)
    monkeypatch.setattr(runtime_backend, "preload_shared_execution_code", lambda: None)
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    monkeypatch.setattr(execution_host, "WorkerExecutionHost", construct)
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", load_extensions)
    signals = SimpleNamespace(failed=Mock())
    dispatcher = SimpleNamespace(bind_runtime=AsyncMock(), mark_failed=AsyncMock())
    loaded = {}
    with pytest.raises(OSError, match="extension directory cannot be read") as caught:
        await service._load_runtime("127.0.0.1", 18000, signals, dispatcher, loaded)

    assert caught.value is extension_error
    assert loaded["runtime"].server is server
    dispatcher.bind_runtime.assert_awaited_once_with(server)
    server.start.assert_not_awaited()
    signals.failed.assert_called_once_with(str(extension_error), code="EXTENSION_LOAD_FAILED")
    dispatcher.mark_failed.assert_awaited_once_with(str(extension_error), code="EXTENSION_LOAD_FAILED")
    # Shutdown can recover the exact constructed owner even though the loader
    # task failed, rather than losing it before any Runtime consumer started.
    failed_loader = asyncio.create_task(_raise(extension_error))
    assert await service._runtime_for_shutdown(failed_loader, loaded, timeout=1) is loaded["runtime"]


async def _raise(error):
    raise error


@pytest.mark.asyncio
async def test_execution_code_overlaps_construction_and_failure_retains_owner(
    monkeypatch, worker_callback_framework, clean_extension_registry,
):
    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from jiuwenswarm.server.worker import execution_host

    barrier = threading.Barrier(2, timeout=2)
    server = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
    owners = []

    def construct(**kwargs):
        barrier.wait()
        return server

    def prepare_code():
        barrier.wait()
        raise ImportError("required execution module failed")

    async def own(value):
        owners.append(value)

    monkeypatch.setattr(runtime_backend, "preload_shared_execution_code", prepare_code)
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    monkeypatch.setattr(execution_host, "WorkerExecutionHost", construct)
    load_extensions = AsyncMock()
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", load_extensions)
    with pytest.raises(ImportError, match="required execution module failed"):
        await runtime_bootstrap.construct_runtime_server(
            "127.0.0.1", 18000, on_constructed=own, telemetry=StartupTelemetry()
        )
    assert owners == [server]
    server.start.assert_not_awaited()
    load_extensions.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("enterprise", [False, True])
async def test_extensions_observe_execution_patches_after_parallel_server_construction(
    monkeypatch, worker_callback_framework, clean_extension_registry, enterprise,
):
    from agent_gateway.extensions.manager import ExtensionManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from jiuwenswarm.server.worker import execution_host

    overlap = threading.Barrier(2, timeout=2)
    patches_installed = threading.Event()
    events = []
    server = SimpleNamespace(start=AsyncMock())

    def prepare_code():
        overlap.wait()
        patches_installed.set()

    def construct(**kwargs):
        overlap.wait()
        events.append("constructed")
        return server

    async def load_extensions(self, *, include_transport_extensions):
        assert include_transport_extensions is False
        assert patches_installed.is_set()
        events.append("extensions")

    async def retain_owner(value):
        assert value is server
        assert set(events) == {"constructed", "extensions"}
        events.append("retained")

    def migrate_multimodal():
        assert "extensions" in events
        assert not server.start.called
        events.append("multimodal-migrated")

    monkeypatch.setattr(runtime_backend, "preload_shared_execution_code", prepare_code)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise" if enterprise else "personal")
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    monkeypatch.setattr(execution_host, "WorkerExecutionHost", construct)
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", load_extensions)
    monkeypatch.setattr("jiuwenswarm.common.multimodal_store.initialize_multimodal_models", migrate_multimodal)

    actual = await runtime_bootstrap.construct_runtime_server(
        "127.0.0.1", 18000, on_constructed=retain_owner, telemetry=StartupTelemetry(),
    )

    assert actual is server
    assert events[-2:] == ["retained", "multimodal-migrated"]
    server.start.assert_not_awaited()


@pytest.mark.parametrize("enterprise", [False, True])
def test_worker_configuration_does_not_write_legacy_switches_before_full_migration(monkeypatch, tmp_path, enterprise):
    events = []
    env_file = tmp_path / ".env"
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_WORKSPACE_READY", "1")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise" if enterprise else "personal")
    monkeypatch.setattr("jiuwenswarm.common.paths.get_env_file", lambda: env_file)
    legacy = Mock(side_effect=lambda path: events.append(("legacy", path)))
    monkeypatch.setattr("jiuwenswarm.common.media_capability_config.migrate_media_capability_switches", legacy)
    monkeypatch.setattr("jiuwenswarm.common.config.migrate_model_business_ids", lambda: events.append("model-ids"))
    monkeypatch.setattr("jiuwenswarm.common.model_migration.migrate_legacy_model_selections", lambda: None)
    for name in ("migrate_legacy_recommendation_switches", "migrate_recommendation_consent_state", "repair_missing_consent_boundary"):
        monkeypatch.setattr(f"jiuwenswarm.agents.harness.common.recommendation.topic_controls.{name}", lambda: None)
    runtime_backend._prepare_worker_configuration()
    legacy.assert_not_called()
    assert events == ["model-ids"]


def test_team_controller_preserves_reporter_without_constructing_unused_team_mode():
    calls = []
    reporter = object()
    controller = SimpleNamespace(set_session_inactive_reporter=lambda value: calls.append(value),
                                 quiesce_session=object())

    def factory():
        calls.append("constructed")
        return controller

    lazy = LazyTeamExecutionController(factory)
    lazy.set_session_inactive_reporter(reporter)
    assert calls == []
    assert lazy.quiesce_session is controller.quiesce_session
    assert calls == ["constructed", reporter]
    assert lazy.quiesce_session is controller.quiesce_session
    assert calls == ["constructed", reporter]


@pytest.mark.asyncio
async def test_first_team_turn_activates_existing_owner_before_execution(monkeypatch):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.runtime import request as request_module

    calls = []
    controller = SimpleNamespace(set_session_inactive_reporter=lambda callback: calls.append(callback))
    lazy = LazyTeamExecutionController(lambda: controller)
    runtime = AgentRuntime(team_execution_controller=lazy, initializer=AsyncMock())
    await runtime.start()
    prepared_agent = object()
    monkeypatch.setattr(request_module, "prepare_chat_turn",
                        AsyncMock(return_value=("team", None, prepared_agent)))
    try:
        request = AgentRequest(request_id="team", channel_id="web", session_id="team-first",
                               params={"mode": "team.work.normal"})
        assert not calls
        prepared = await runtime._prepare_chat_turn(request, "web")
        assert prepared[2] is prepared_agent
        assert calls == [runtime.record_session_inactive_by_id]
    finally:
        await runtime.close()
