# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Basic tag operations through installed plugins and the default CORE."""

import json
from pathlib import Path
import queue
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import Event, HandlerLevel, SessionContext

from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.server.runtime.session import lifecycle, session_history, session_metadata as sm
from .management.support import write_package


@pytest.fixture
def storage(tmp_path, monkeypatch):
    from jiuwenswarm.common import utils

    root = tmp_path / "sessions"
    root.mkdir()
    for module in (lifecycle, session_history, sm, utils):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: root)
    for name in ("_METADATA_CACHE", "_METADATA_CACHE_GENERATIONS", "_CACHE_DISK_STAMPS",
                 "_PENDING_FIELDS", "_SESSION_REBIND_GEN"):
        monkeypatch.setattr(sm, name, {})
    monkeypatch.setattr(sm, "_ensure_worker_started", lambda: None)
    monkeypatch.setattr(sm, "_METADATA_QUEUE", queue.Queue(maxsize=1))
    directory = root / "session-a"
    directory.mkdir()
    path = directory / "metadata.json"
    metadata = {"session_id": "session-a", "title": "orders", "channel_id": "web", "user_id": "alice",
                "project_id": "default", "mode": "agent.work.normal", "message_count": 7,
                "last_message_at": 123.0, "round_id": 3}
    path.write_text(json.dumps(metadata), encoding="utf-8")
    return SimpleNamespace(root=root, path=path, original=metadata,
                           context=SessionContext("session-a", metadata={"channel_id": "web", "user_id": "alice"}))


def _disk(store):
    return json.loads(store.path.read_text(encoding="utf-8"))


@pytest.fixture
async def host(storage, tmp_path, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_store_dir", lambda: tmp_path / "store")
    monkeypatch.setattr(assembly, "resolve_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.json")
    instance = await assembly.install_extensions()
    assert instance is not None
    try:
        yield SimpleNamespace(instance=instance, store=storage, tmp=tmp_path)
    finally:
        await assembly.shutdown_extensions()


async def _install(host, name="tags.policy", *, read="return await next_handler(event)", change="return await next_handler(event)"):
    source = '''from openjiuwen.core.events import Event
class Policy:
    def register(self, registrar):
        registrar.register_event_handler("session.tags", self.read, {}, "user")
        registrar.register_event_handler("session.tag", self.change, {}, "user")
    async def read(self, event, ops, next_handler):
READ
    async def change(self, event, ops, next_handler):
CHANGE
def create_extension():
    return Policy()
'''.replace("READ", "\n".join("        " + line for line in read.splitlines())).replace(
    "CHANGE", "\n".join("        " + line for line in change.splitlines()))
    package = write_package(host.tmp / "source", package_id=name, module_source=source)
    assert (await host.instance.manager.install([package]))[0].status == "SUCCESS"


async def _example(host):
    directory = Path(__file__).resolve().parents[3] / "examples/extensions_v2/session_tags"
    archive = host.tmp / "tags.zip"
    with ZipFile(archive, "w") as package:
        for name in ("manifest.json", "extension.py", "README.md", "README_EN.md"):
            package.write(directory / name, name)
    assert (await host.instance.manager.install([archive]))[0].status == "SUCCESS"
    return archive


async def _command(host, args, context=None):
    from jiuwenswarm.extensions_v2.event_types.server_run_command import CommandOrigin
    from jiuwenswarm.server.runtime.commands.run_command_events import dispatch_server_run_command

    native = AsyncMock()
    result = await dispatch_server_run_command(
        host.instance.bus, context or host.store.context, command="session_tag", args=args,
        origin=CommandOrigin("composer"), execute=native, record_context=AsyncMock(),
    )
    native.assert_not_awaited()
    return json.loads(result.output.text)


async def test_installed_example_tag_crud_and_reload(host):
    archive = await _example(host)
    assert await _command(host, "read") == {"tags": []}
    assert await _command(host, "add 待处理") == {"tags": ["待处理"], "changed": True}
    assert await _command(host, "add 待处理") == {"tags": ["待处理"], "changed": False}
    assert await _command(host, "read") == {"tags": ["待处理"]}
    assert await _command(host, "rename 待处理 已完成") == {"tags": ["已完成"], "changed": True}
    assert _disk(host.store) == {**host.store.original, "tags": ["已完成"]}
    assert (await host.instance.manager.uninstall("example.session-tags")).status == "SUCCESS"
    assert (await host.instance.manager.install([archive]))[0].status == "SUCCESS"
    assert await _command(host, "read") == {"tags": ["已完成"]}
    assert await _command(host, "remove 已完成") == {"tags": [], "changed": True}
    assert await _command(host, "read") == {"tags": []}
    assert _disk(host.store) == {**host.store.original, "tags": []}


async def test_user_builtin_core_roundtrip_rewrites_label(host):
    await _example(host)
    await _install(host, change='return await next_handler(Event(event.event_type, {**event.event_input, "tag": "canonical"}))')
    trace = []
    async def builtin(event, ops, next_handler):
        trace.append(("before", _disk(host.store).get("tags", [])))
        result = await next_handler(event)
        trace.append(("after", _disk(host.store)["tags"]))
        return result
    host.instance.bus.register_event_handler("session.tag", builtin, {}, HandlerLevel.BUILTIN)
    assert await _command(host, "add alias") == {"tags": ["canonical"], "changed": True}
    assert trace == [("before", []), ("after", ["canonical"])]


async def test_denial_and_query_views_do_not_modify_disk(host):
    await _example(host)
    await _install(host, read='return {"value": ["display-only"]}', change='return {"deny": "reserved"}')
    assert await _command(host, "read") == {"tags": ["display-only"]}
    assert await _command(host, "add x") == {"error": "DENIED"}
    assert _disk(host.store) == host.store.original


async def test_default_core_ops_work_without_inner_user_policies(host):
    source = '''class Caller:
    def register(self, registrar):
        registrar.register_event_handler("test.tags", self.call, {}, "user")
    async def call(self, event, ops, next_handler):
        if event.event_input["action"] == "read":
            return await ops.session.tags()
        return await ops.session.tag(event.event_input["tag"], action=event.event_input["action"])
def create_extension():
    return Caller()
'''
    async def original_core(event, ops, next_handler):
        return None
    host.instance.bus.register_event_type("test.tags", lambda value, pattern: True, original_core)
    package = write_package(host.tmp / "source", package_id="tags.caller", module_source=source)
    assert (await host.instance.manager.install([package]))[0].status == "SUCCESS"
    result = await host.instance.bus.trigger(Event("test.tags", {"tag": "default", "action": "add"}), host.store.context)
    assert result["tags"] == ["default"] and result["changed"] is True
    assert list(await host.instance.bus.trigger(Event("test.tags", {"action": "read"}), host.store.context)) == ["default"]
    sm.update_session_metadata(session_id="session-a", title="chat changed", sync_write=True, touch_last_message_at=False)
    assert _disk(host.store)["tags"] == ["default"]
    assert _disk(host.store)["title"] == "chat changed"


async def test_plugin_tag_operations_use_the_current_session(host):
    second = host.store.root / "session-b" / "metadata.json"
    second.parent.mkdir()
    metadata = {**host.store.original, "session_id": "session-b"}
    second.write_text(json.dumps(metadata), encoding="utf-8")
    context = SessionContext("session-b", metadata={"channel_id": "web", "user_id": "alice"})
    await _example(host)
    assert await _command(host, "add A") == {"tags": ["A"], "changed": True}
    assert await _command(host, "add B", context) == {"tags": ["B"], "changed": True}
    assert await _command(host, "read") == {"tags": ["A"]}
    assert await _command(host, "read", context) == {"tags": ["B"]}
    assert _disk(host.store) == {**host.store.original, "tags": ["A"]}
    assert json.loads(second.read_text(encoding="utf-8")) == {**metadata, "tags": ["B"]}
