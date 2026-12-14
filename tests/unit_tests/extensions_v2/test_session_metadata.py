# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Real package/Ops/EventBus acceptance over existing session metadata storage."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zipfile import ZipFile

import pytest
import pytest_asyncio
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.common import utils
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
from jiuwenswarm.extensions_v2.event_types.session_metadata import METADATA_FIELDS, valid_session_metadata_view
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.extensions_v2.query_dispatch import detached_copy
from jiuwenswarm.server.runtime.commands.run_command_events import dispatch_server_run_command
from jiuwenswarm.server.runtime.session import lifecycle, query_metadata, session_history, session_metadata
from .management.support import write_package

pytestmark = pytest.mark.asyncio

USER_CODE = '''
import asyncio
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
from jiuwenswarm.extensions_v2.query_dispatch import current_query_origin

class Reader:
    def register(self, registrar):
        registrar.register_event_handler("test.metadata", self.read, {})
        registrar.register_event_handler("session.metadata", self.observe, {})
    async def read(self, event, ops, next_handler):
        await ops.probe.capture()
        try:
            action = event.event_input.get("action")
            if action == "arguments":
                try:
                    await ops.session.metadata(session_id="other")
                except TypeError:
                    return "arguments-rejected"
            if action == "child":
                return await asyncio.create_task(ops.session.metadata())
            value = await ops.session.metadata()
            if action == "mutate":
                value["title"] = "local only"
                value["tags"].append("local-only")
                return await ops.session.metadata()
            return value
        except SessionQueryError as failure:
            return {"error": failure.code, "reason": getattr(failure, "reason", None)}
        except RuntimeError:
            return {"error": "MISSING_CONTEXT"}
    async def observe(self, event, ops, next_handler):
        origin = current_query_origin()
        await ops.probe.record("before", {"session_id": ops.session_context.session_id,
                                        "caller": None if origin is None else origin.package})
        value = await next_handler(event)
        await ops.probe.record("after", value)
        return value
def create_extension():
    return Reader()
'''


def _raw(session_id="session-a"):
    return {
        "session_id": session_id, "channel_id": "web", "user_id": "alice", "title": "Order review",
        "type": "chat", "mode": "agent.work.normal", "work_mode": "work", "project_id": "project-a",
        "created_at": 1797200000, "last_message_at": 1797200120, "last_user_message_at": 1797200100,
        "message_count": 8, "pinned": True, "pin_order": 2, "tags": ["review", "urgent"],
        "api_key": "must-not-leak", "delivery_context": {"address": "private"},
        "channel_metadata": {"private": True}, "session_harness_checkpoint": {"token": "private"},
        "model_selection": {"api_key": "private"}, "project_dir": "private-directory",
    }


def _save(root: Path, data=None, sid="session-a"):
    directory = root / sid
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "metadata.json"
    path.write_text(json.dumps(_raw(sid) if data is None else data), encoding="utf-8")
    return path


@pytest_asyncio.fixture
async def metadata_host(tmp_path, monkeypatch):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.yaml")
    original = assembly.bootstrap.register_handlers
    captured, records = [], []

    async def capture(ops):
        captured.append(ops)

    async def record(ops, phase, value):
        records.append((phase, detached_copy(value)))

    async def build(event, ops, next_handler):
        builder = await next_handler(event)
        builder.add_namespace("probe")
        builder.add_method("probe", "capture", capture)
        builder.add_method("probe", "record", record)
        return builder

    def register(bus, webui, **kwargs):
        original(bus, webui, **kwargs)
        bus.register_event_handler("ops.build", build, {}, HandlerLevel.BUILTIN)

    monkeypatch.setattr(assembly.bootstrap, "register_handlers", register)
    server = SimpleNamespace(send_push=AsyncMock(), _execution_runtime=Mock(side_effect=AssertionError("read only")))
    instance = await assembly.install_extensions(server)
    assert instance is not None

    async def core(event, ops, next_handler):
        return None

    instance.bus.register_event_type("test.metadata", lambda value, pattern: True, core)
    package = write_package(tmp_path / "source", package_id="metadata.reader", module_source=USER_CODE)
    assert (await instance.manager.install([package]))[0].status == "SUCCESS"
    path = _save(root)
    context = SessionContext("session-a", metadata={"channel_id": "web", "user_id": "alice"})
    try:
        yield SimpleNamespace(host=instance, context=context, root=root, path=path, captured=captured,
                              records=records, server=server)
    finally:
        await assembly.shutdown_extensions()
        server._execution_runtime.assert_not_called()


async def _read(fixture, context=None, action=None):
    return await fixture.host.bus.trigger(Event("test.metadata", {"action": action}),
                                          fixture.context if context is None else context)


async def test_real_package_reads_allowlisted_copy_and_current_binding(metadata_host):
    f = metadata_host
    before = f.path.read_bytes()
    value = await _read(f)
    assert set(value) == set(METADATA_FIELDS)
    assert value == {name: _raw()[name] for name in METADATA_FIELDS}
    assert f.records[0] == ("before", {"session_id": "session-a", "caller": "metadata.reader"})
    assert f.records[1] == ("after", {"value": value})
    assert f.path.read_bytes() == before
    assert "must-not-leak" not in json.dumps(value)
    f.server.send_push.assert_not_awaited()


async def test_mutating_returned_nested_labels_cannot_change_storage_or_later_queries(metadata_host):
    f = metadata_host
    before = f.path.read_bytes()
    value = await _read(f, action="mutate")
    assert value["title"] == "Order review" and value["tags"] == ["review", "urgent"]
    assert f.path.read_bytes() == before


async def test_existing_reader_is_reused_without_inference_or_writeback(metadata_host, monkeypatch):
    f = metadata_host
    original = session_metadata._read_metadata_with_status
    calls = []

    def observed(sid, cache_bust=False, **kwargs):
        calls.append((sid, cache_bust, kwargs))
        return original(sid, cache_bust=cache_bust, **kwargs)

    monkeypatch.setattr(session_metadata, "_read_metadata_with_status", observed)
    inference = Mock(side_effect=AssertionError("no project inference"))
    writer = Mock(side_effect=AssertionError("no writeback"))
    monkeypatch.setattr(session_metadata, "_build_project_lookup", inference)
    monkeypatch.setattr(session_metadata, "_enqueue_write", writer)
    raw = {"title": "legacy"}
    _save(f.root, raw)
    before = f.path.read_bytes()
    value = await _read(f, SessionContext("session-a"))
    assert value["session_id"] == "session-a" and value["mode"] == "unknown"
    assert value["work_mode"] == "work" and value["tags"] == []
    assert value["created_at"] == 0 and value["last_user_message_at"] is None
    assert calls and calls[0][0:2] == ("session-a", True) and calls[0][2]["archived"] is False
    assert f.path.read_bytes() == before
    inference.assert_not_called()
    writer.assert_not_called()


async def test_reads_committed_file_not_stale_or_pending_metadata_cache(metadata_host):
    f = metadata_host
    assert (await _read(f))["title"] == "Order review"
    data = _raw()
    data.update(title="Saved update", tags=["done"])
    _save(f.root, data)
    assert (await _read(f))["tags"] == ["done"]
    key = session_metadata._metadata_cache_key("session-a")
    with session_metadata._CACHE_LOCK:
        session_metadata._METADATA_CACHE[key] = {**data, "title": "uncommitted cache"}
    try:
        assert (await _read(f))["title"] == "Saved update"
    finally:
        session_metadata.remove_session_metadata_cache("session-a")


@pytest.mark.parametrize("kind", ["unknown", "missing-metadata", "empty", "deleted", "archived"])
async def test_absent_inactive_or_metadataless_sessions_return_none(metadata_host, kind):
    f = metadata_host
    context = f.context
    if kind == "unknown":
        context = SessionContext("missing")
    elif kind == "missing-metadata":
        f.path.unlink()
    elif kind == "empty":
        f.path.write_text("{}", encoding="utf-8")
    else:
        with lifecycle.resource_lock("session", "session-a"):
            state = {"deleted": True} if kind == "deleted" else {"operation": {"kind": "archive", "status": "running"}}
            lifecycle.atomic_json(lifecycle.resource_path("session", "session-a"), state)
    assert await _read(f, context) is None
    assert not (f.root / "missing").exists()


@pytest.mark.parametrize("content", ["", "{invalid", "[]", "null"])
async def test_corrupt_file_is_not_disguised_as_none(metadata_host, content):
    f = metadata_host
    f.path.write_text(content, encoding="utf-8")
    assert (await _read(f))["error"] == "METADATA_READ_FAILED"


@pytest.mark.parametrize("field,value", [("title", {"secret": "do-not-stringify"}), ("message_count", True),
    ("message_count", -1), ("pinned", "false"), ("pin_order", -1), ("created_at", float("nan")),
    ("work_mode", False), ("tags", ["duplicate", "duplicate"]), ("tags", [" leading"]),
    ("tags", ["a\u200bb"]), ("tags", ["x" * 65])])
async def test_malformed_public_fields_fail_without_coercing_or_leaking(metadata_host, field, value):
    f = metadata_host
    data = _raw()
    data[field] = value
    _save(f.root, data)
    assert (await _read(f))["error"] == "METADATA_READ_FAILED"


@pytest.mark.parametrize("field", ["channel_id", "user_id"])
@pytest.mark.parametrize("case", ["mismatch", "missing-context", "missing-stored", "both-missing"])
async def test_owner_binding_is_required_on_both_sides(metadata_host, field, case):
    f = metadata_host
    data, bound = _raw(), dict(f.context.metadata)
    if case == "mismatch":
        bound[field] = "other"
    if case in {"missing-context", "both-missing"}:
        bound.pop(field)
    if case in {"missing-stored", "both-missing"}:
        data.pop(field)
    _save(f.root, data)
    result = await _read(f, SessionContext("session-a", metadata=bound))
    assert result.get("error") == "METADATA_ACCESS_DENIED" if case != "both-missing" else result["session_id"] == "session-a"


async def test_a_and_b_are_selected_by_platform_binding(metadata_host):
    f = metadata_host
    data = _raw("session-b")
    data.update(title="Session B", tags=["B"])
    _save(f.root, data, sid="session-b")
    view = await _read(f, SessionContext("session-b", metadata=f.context.metadata))
    assert view["session_id"] == "session-b" and view["tags"] == ["B"]
    assert (await _read(f))["tags"] == ["review", "urgent"]


async def test_wrong_disk_or_final_result_session_id_is_rejected(metadata_host):
    f = metadata_host
    data = _raw("another")
    _save(f.root, data)
    assert (await _read(f))["error"] == "METADATA_BINDING_MISMATCH"
    _save(f.root)

    async def redirect(event, ops, next_handler):
        value = await next_handler(event)
        value["value"]["session_id"] = "other"
        return value

    f.host.bus.register_event_handler("session.metadata", redirect, {}, HandlerLevel.USER)
    assert (await _read(f))["error"] == "INVALID_QUERY_RESULT"


async def test_user_can_deny_or_customize_only_query_view(metadata_host):
    f = metadata_host

    async def deny(event, ops, next_handler):
        return {"deny": "plugin policy"}

    handler = f.host.bus.register_event_handler("session.metadata", deny, {}, HandlerLevel.USER)
    assert (await _read(f))["error"] == "DENIED"
    f.host.bus.unregister_event_handler(handler)

    async def redact(event, ops, next_handler):
        result = await next_handler(event)
        result["value"]["title"] = "redacted"
        result["value"]["tags"] = []
        return result

    f.host.bus.register_event_handler("session.metadata", redact, {}, HandlerLevel.USER)
    assert (await _read(f))["title"] == "redacted"
    assert json.loads(f.path.read_text(encoding="utf-8"))["title"] == "Order review"


async def test_invalid_input_unknown_output_keys_and_recursive_ops(metadata_host):
    f = metadata_host
    assert await _read(f, action="arguments") == "arguments-rejected"
    with pytest.raises(Exception):
        await f.host.bus.trigger(Event("session.metadata", {"session_id": "other"}), f.context)
    assert not valid_session_metadata_view({**{name: _raw()[name] for name in METADATA_FIELDS}, "api_key": "private"})

    code = '''
from jiuwenswarm.extensions_v2.event_types.session_queries import SessionQueryError
class Policy:
    def register(self, registrar):
        registrar.register_event_handler("session.metadata", self.handle, {})
    async def handle(self, event, ops, next_handler):
        try:
            await ops.session.metadata()
        except SessionQueryError as failure:
            await ops.probe.record("recursive", {"error": failure.code})
        return await next_handler(event)
def create_extension():
    return Policy()
'''
    package = write_package(f.root.parent / "policy", package_id="metadata.policy", module_source=code)
    assert (await f.host.manager.install([package]))[0].status == "SUCCESS"
    assert (await _read(f))["session_id"] == "session-a"
    assert ("recursive", {"error": "QUERY_REENTRANT"}) in f.records


async def test_user_cannot_add_private_output_fields(metadata_host):
    f = metadata_host
    entered = []

    async def invalid(event, ops, next_handler):
        result = await next_handler(event)
        # Return a new mapping so the retained downstream receipt stays valid.
        entered.append(True)
        return {"value": {**result["value"], "api_key": "not-public"}}

    f.host.bus.register_event_handler("session.metadata", invalid, {}, HandlerLevel.USER)
    result = await _read(f)
    assert entered == [True] and set(result) == set(METADATA_FIELDS)
    assert "api_key" not in result


async def test_read_error_has_stable_code_without_storage_details(metadata_host, monkeypatch):
    f = metadata_host

    def denied(*args, **kwargs):
        raise PermissionError("secret path and credential")

    monkeypatch.setattr(session_metadata, "_read_metadata_with_status", denied)
    result = await _read(f)
    assert result == {"error": "METADATA_READ_FAILED", "reason": None}
    assert "secret" not in json.dumps(result)


async def test_missing_context_escaped_and_child_task_ops_are_rejected(metadata_host):
    f = metadata_host
    assert (await f.host.bus.trigger(Event("test.metadata", {}), None))["error"] == "MISSING_CONTEXT"
    assert (await _read(f, action="child"))["error"] == "METADATA_UNBOUND_INVOCATION"
    assert (await _read(f))["session_id"] == "session-a"
    with pytest.raises(SessionQueryError, match="METADATA_UNBOUND_INVOCATION"):
        await f.captured[-1].session.metadata()


async def test_background_disk_wait_does_not_block_event_loop_and_cancel_releases_frame(metadata_host, monkeypatch):
    f = metadata_host
    entered, release = threading.Event(), threading.Event()
    original = session_metadata._read_metadata_with_status

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(session_metadata, "_read_metadata_with_status", blocked)
    task = asyncio.create_task(_read(f))
    try:
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set() and not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    monkeypatch.setattr(session_metadata, "_read_metadata_with_status", original)
    assert (await _read(f))["session_id"] == "session-a"


async def test_current_tenant_scope_not_process_global_cache(metadata_host, monkeypatch, tmp_path):
    f = metadata_host
    base = tmp_path / "tenants"

    def root():
        return base / (TenantContext.current_tenant_key() or "none")

    for key in ("tenant-a", "tenant-b"):
        data = _raw()
        data["title"] = key
        _save(base / key, data)
    monkeypatch.setattr(utils, "get_agent_sessions_dir", root)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", root)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", root)

    async def read(key):
        with TenantContext.scoped(key):
            return await _read(f)

    a, b = await asyncio.gather(read("tenant-a"), read("tenant-b"))
    assert a["title"] == "tenant-a" and b["title"] == "tenant-b"


async def test_real_example_zip_and_command_prove_binding_and_return_fields(metadata_host, tmp_path):
    f = metadata_host
    directory = Path(__file__).resolve().parents[3] / "examples/extensions_v2/session_metadata"
    archive = tmp_path / "session-metadata.zip"
    with ZipFile(archive, "w") as package:
        for path in directory.iterdir():
            if path.is_file():
                package.write(path, path.name)
    assert (await f.host.manager.install([archive]))[0].status == "SUCCESS"
    native, record = AsyncMock(), AsyncMock()
    result = await dispatch_server_run_command(
        f.host.bus, f.context, command="session_metadata", args="", origin=CommandOrigin("composer"),
        execute=native, record_context=record,
    )
    value = json.loads(result.output.text)
    assert value["session_id"] == value["metadata"]["session_id"] == "session-a"
    assert value["metadata"]["tags"] == ["review", "urgent"]
    assert set(value["metadata"]) == set(METADATA_FIELDS)
    native.assert_not_awaited()
    record.assert_not_awaited()
    f.server.send_push.assert_not_awaited()
    (tmp_path / "metadata-plugin-receipt.json").write_text(json.dumps(value), encoding="utf-8")
    assert (await f.host.manager.uninstall("example.session-metadata")).status == "SUCCESS"
