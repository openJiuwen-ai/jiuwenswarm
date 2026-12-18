# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tag metadata preservation and existing state/usage integration checks."""

import json
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.events import Event

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.session_measure import SESSION_MEASURE_EVENT
from jiuwenswarm.extensions_v2.session_measure.context_usage import notify_context_usage
from jiuwenswarm.extensions_v2.session_measure.service import SessionMeasurementService
from jiuwenswarm.runtime.service import AgentRuntime
from jiuwenswarm.runtime.session import RuntimeSessionCoordinator
from jiuwenswarm.server.runtime.session import history_context
from .management.support import write_package
from .test_session_tags import host, storage, _command, _example
from .test_session_usage_ops import _window, sessions


async def test_tag_changes_preserve_non_tag_metadata(host):
    before = {**host.store.original, "project_dir": str(host.tmp / "saved-workspace"),
              "type": "single_chat", "npc_session": False, "tags": ["old", "keep"]}
    host.store.path.write_text(json.dumps(before), encoding="utf-8")
    (host.store.path.parent / "group.json").write_text("{}", encoding="utf-8")
    await _example(host)
    for command, tags in (("add added", ["old", "keep", "added"]),
                          ("rename old renamed", ["renamed", "keep", "added"]),
                          ("remove renamed", ["keep", "added"])):
        assert await _command(host, command) == {"tags": tags, "changed": True}
        assert json.loads(host.store.path.read_text(encoding="utf-8")) == {**before, "tags": tags}


async def test_installed_plugin_can_mutate_tags_and_read_state_in_one_assembly(storage, tmp_path, monkeypatch):
    """Both independently added assembly services must retain the same trusted binding."""
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_store_dir", lambda: tmp_path / "store")
    monkeypatch.setattr(assembly, "resolve_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.json")
    coordinator = RuntimeSessionCoordinator()
    initializer = AsyncMock(side_effect=AssertionError("extension queries must not initialize an Agent"))
    runtime = AgentRuntime(agent_manager=SimpleNamespace(), session_coordinator=coordinator, initializer=initializer)
    server = SimpleNamespace(_runtime=runtime, _agent_manager=runtime.agent_manager, send_push=AsyncMock())
    source = '''class Probe:
    def register(self, registrar):
        registrar.register_event_handler("test.tags_state", self.run, {}, "user")
    async def run(self, event, ops, next_handler):
        before = await ops.session.state()
        added = await ops.session.tag("old", action="add")
        renamed = await ops.session.tag("old", action="rename", new_tag="renamed")
        tags = await ops.session.tags()
        removed = await ops.session.tag("renamed", action="remove")
        after = await ops.session.state()
        return {"before": before, "added": added, "renamed": renamed, "tags": tags,
                "removed": removed, "after": after, "session_id": ops.session_context.session_id}
def create_extension():
    return Probe()
'''
    try:
        await coordinator.register_session("session-a", "web")
        instance = await assembly.install_extensions(server)
        assert instance is not None and instance.tags is not None and instance.state_reader is not None

        async def core(event, ops, next_handler):
            raise AssertionError("installed probe must handle the event")

        instance.bus.register_event_type("test.tags_state", lambda value, pattern: True, core)
        package = write_package(tmp_path / "source", package_id="tags-state.probe", module_source=source)
        assert (await instance.manager.install([package]))[0].status == "SUCCESS"
        result = await instance.bus.trigger(Event("test.tags_state", {}), storage.context)
        expected_state = {"session_id": "session-a", "loaded": True, "generation": 1,
                          "state": "ready", "executions": []}
        assert result["session_id"] == "session-a"
        assert result["before"] == result["after"] == expected_state
        assert result["added"] == {"tags": ["old"], "changed": True}
        assert result["renamed"] == {"tags": ["renamed"], "changed": True}
        assert result["tags"] == ["renamed"]
        assert result["removed"] == {"tags": [], "changed": True}
        assert json.loads(storage.path.read_text(encoding="utf-8")) == {**storage.original, "tags": []}
        assert runtime.get_session_snapshot("session-a").state.value == "ready"
    finally:
        await assembly.shutdown_extensions()
        await coordinator.close()
        initializer.assert_not_awaited()


def _usage_bus(monkeypatch):
    bus = SimpleNamespace(trigger=AsyncMock())
    service = SessionMeasurementService(bus, invocation_guard=lambda ops: True)
    monkeypatch.setattr(assembly, "get_measurement_service", lambda: service)
    return bus


@pytest.mark.parametrize("metadata", [
    None,
    MappingProxyType({"channel_id": "web", "user_id": "alice", "private": "not public"}),
])
async def test_usage_identity_accepts_missing_or_readonly_metadata(monkeypatch, metadata, sessions):
    bus = _usage_bus(monkeypatch)
    monkeypatch.setattr(history_context, "bound_history_context", lambda session_id: SimpleNamespace(metadata=metadata))
    task = notify_context_usage(
        "session-a", "round-a", usage={"total_tokens": 1}, context_usage=_window("session-a"),
    )
    assert task is not None
    await task
    bus.trigger.assert_awaited_once()
    event, context = bus.trigger.await_args.args
    assert event.event_type == SESSION_MEASURE_EVENT
    assert context.session_id == "session-a"
    identities = {key: value for key, value in context.metadata.items() if key in ("channel_id", "user_id")}
    assert identities == ({} if metadata is None else {"channel_id": "web", "user_id": "alice"})
    assert "private" not in context.metadata


@pytest.mark.parametrize("fault", ["lookup", "attribute", "mapping", "invalid-type"])
async def test_usage_identity_capture_failure_cannot_escape_or_dispatch_anonymous_context(monkeypatch, fault):
    bus = _usage_bus(monkeypatch)

    class BrokenContext:
        @property
        def metadata(self):
            raise RuntimeError("controlled context accessor failure")

    class BrokenMapping(dict):
        def __contains__(self, key):
            raise OSError("controlled identity lookup failure")

    def lookup(session_id):
        if fault == "lookup":
            raise RuntimeError("controlled binding lookup failure")
        if fault == "attribute":
            return BrokenContext()
        metadata = BrokenMapping() if fault == "mapping" else ["invalid metadata"]
        return SimpleNamespace(metadata=metadata)

    monkeypatch.setattr(history_context, "bound_history_context", lookup)
    task = notify_context_usage(
        "session-a", "round-a", usage={"total_tokens": 1}, context_usage=_window("session-a"),
    )
    if task is not None:
        await task
    assert task is None
    bus.trigger.assert_not_awaited()
