# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Installed-package label calls, independent disk receipts and fenced races."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest

from openjiuwen.core.events import Event, HandlerLevel, SessionContext
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.session_tags import (
    SessionTagError, normalize_tag, valid_tag_output, valid_tags,
)
from jiuwenswarm.extensions_v2.session_tags.dispatch import current_tag_frame
from jiuwenswarm.server.runtime.session import lifecycle, session_history, session_metadata as sm
from jiuwenswarm.server.runtime.session.session_tags import read_session_tags, update_session_tag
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


def test_old_session_is_empty_without_read_writeback_and_changes_are_idempotent(storage):
    before = storage.path.read_bytes()
    assert read_session_tags(storage.context) == []
    assert storage.path.read_bytes() == before
    assert update_session_tag(storage.context, " 待处理 ", "add") == {"tags": ["待处理"], "changed": True}
    assert update_session_tag(storage.context, "待处理", "add")["changed"] is False
    assert update_session_tag(storage.context, "missing", "remove")["changed"] is False
    assert update_session_tag(storage.context, "待处理", "remove") == {"tags": [], "changed": True}
    assert _disk(storage) == {**storage.original, "tags": []}


@pytest.mark.parametrize("value", [None, 1, "", "   ", "a" * 65, "a\nb", "\tx", "x\x00", "a\u200bb"])
def test_invalid_label_never_writes(storage, value):
    before = storage.path.read_bytes()
    with pytest.raises(SessionTagError, match="INVALID_TAG"):
        update_session_tag(storage.context, value, "add")
    assert storage.path.read_bytes() == before


def test_unicode_case_order_and_capacity(storage):
    assert normalize_tag("e\u0301") == "é"
    for value in ("e\u0301", "é", "Bug", "bug"):
        update_session_tag(storage.context, value, "add")
    assert read_session_tags(storage.context) == ["é", "Bug", "bug"]
    for number in range(29):
        update_session_tag(storage.context, str(number), "add")
    assert not update_session_tag(storage.context, "Bug", "add")["changed"]
    with pytest.raises(SessionTagError, match="TAG_LIMIT_EXCEEDED"):
        update_session_tag(storage.context, "overflow", "add")
    update_session_tag(storage.context, "Bug", "remove")
    assert update_session_tag(storage.context, "overflow", "add")["changed"]


@pytest.mark.parametrize("value", [None, "broken", ["duplicate", "duplicate"], [" padded "], [1]])
def test_corrupt_stored_labels_fail_instead_of_becoming_empty(storage, value):
    storage.path.write_text(json.dumps({**storage.original, "tags": value}), encoding="utf-8")
    before = storage.path.read_bytes()
    with pytest.raises(SessionTagError, match="TAG_DATA_INVALID"):
        read_session_tags(storage.context)
    assert storage.path.read_bytes() == before


@pytest.mark.parametrize("identity", [{}, {"channel_id": "web"}, {"channel_id": "web", "user_id": "bob"},
                                     {"channel_id": "tui", "user_id": "alice"}])
def test_identity_is_not_inferred_from_target_metadata(storage, identity):
    with pytest.raises(SessionTagError, match="TAG_ACCESS_DENIED"):
        read_session_tags(SessionContext("session-a", metadata=identity))
    assert _disk(storage) == storage.original


def test_nonexistent_session_never_creates_a_directory(storage):
    with pytest.raises(SessionTagError, match="TAG_SESSION_NOT_FOUND"):
        update_session_tag(SessionContext("missing"), "x", "add")
    assert not (storage.root / "missing").exists()


@pytest.mark.parametrize("flag", ["blocked", "write_blocked"])
def test_lifecycle_write_barrier_prevents_changes(storage, flag):
    with lifecycle.resource_lock("session", "session-a"):
        lifecycle.save_locked("session", "session-a", {flag: True})
    with pytest.raises(SessionTagError, match="TAG_LIFECYCLE_BLOCKED"):
        update_session_tag(storage.context, "x", "add")
    assert _disk(storage) == storage.original


def test_generation_change_prevents_stale_policy_commit(storage):
    with lifecycle.resource_lock("session", "session-a"):
        lifecycle.save_locked("session", "session-a", {"generation": 2})
    with pytest.raises(SessionTagError, match="TAG_LIFECYCLE_BLOCKED"):
        update_session_tag(storage.context, "x", "add", generation=1)
    assert _disk(storage) == storage.original


def test_concurrent_additions_keep_both_tags_and_untouched_fields(storage):
    barrier = threading.Barrier(2)

    def add(label):
        barrier.wait(timeout=5)
        try:
            return update_session_tag(storage.context, label, "add")
        except SessionTagError as error:
            raise AssertionError(f"concurrent writer failed: {error.code}; cause={error.__context__!r}") from error

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(add, ["one", "two"]))
    assert all(item["changed"] for item in outcomes)
    assert set(_disk(storage)["tags"]) == {"one", "two"}
    assert {key: value for key, value in _disk(storage).items() if key != "tags"} == storage.original


@pytest.mark.parametrize("mode", ["sync", "queued", "fallback"])
def test_stale_metadata_writers_preserve_latest_tags(storage, mode):
    stale = {**storage.original, "tags": ["old"], "title": "new title"}
    if mode == "queued":
        sm._enqueue_write("session-a", stale)
    elif mode == "fallback":
        sm._METADATA_QUEUE.put_nowait(("occupied", {}, None))
    update_session_tag(storage.context, "new", "add")
    if mode == "queued":
        sid, value, options = sm._METADATA_QUEUE.get_nowait()
        sm._write_metadata_sync(sid, value, options)
        sm._METADATA_QUEUE.task_done()
    elif mode == "fallback":
        sm._enqueue_write("session-a", stale)
    else:
        sm._write_metadata_sync("session-a", stale)
    assert _disk(storage)["tags"] == ["new"]
    assert _disk(storage)["title"] == "new title"
    assert sm.get_session_metadata("session-a", enable_writeback=False)["tags"] == ["new"]


def test_queued_snapshot_cannot_publish_stale_tags_through_a_fresh_cache(storage):
    stale = {**storage.original, "tags": ["old"], "title": "pending title"}
    update_session_tag(storage.context, "new", "add")
    assert sm.get_session_metadata("session-a", enable_writeback=False)["tags"] == ["new"]
    sm._enqueue_write("session-a", stale)
    pending = sm.get_session_metadata("session-a", enable_writeback=False)
    assert pending["tags"] == ["new"]
    assert pending["title"] == "pending title"
    assert _disk(storage)["tags"] == ["new"]


def test_invalid_result_shapes_are_rejected():
    for value in ({"value": {"tags": [], "changed": 1}}, {"value": {"tags": [], "changed": True, "session_id": "b"}},
                  {"value": {"tags": ["x", "x"], "changed": True}}, {"deny": ""}):
        assert not valid_tag_output(value)
    assert not valid_tags(["x"] * 33)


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
    assert current_tag_frame() is None
    return json.loads(result.output.text)


async def test_real_example_zip_add_read_remove_and_reload(host):
    archive = await _example(host)
    assert await _command(host, "add 待处理") == {"tags": ["待处理"], "changed": True}
    assert _disk(host.store)["tags"] == ["待处理"]
    assert await _command(host, "read") == {"tags": ["待处理"]}
    assert (await host.instance.manager.uninstall("example.session-tags")).status == "SUCCESS"
    assert (await host.instance.manager.install([archive]))[0].status == "SUCCESS"
    assert await _command(host, "remove 待处理") == {"tags": [], "changed": True}
    assert await _command(host, "read") == {"tags": []}
    assert _disk(host.store)["tags"] == []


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


@pytest.mark.parametrize("body", [
    'return {"value": {"tags": ["fake"], "changed": True}}',
    'await next_handler(event)\nreturn {"deny": "too late"}',
    'await next_handler(event)\nreturn {"value": {"tags": ["fake"], "changed": False}}',
    'await next_handler(event)\nraise RuntimeError("post commit")',
    'await next_handler(event)\nreturn await next_handler(event)',
])
async def test_only_real_receipts_can_report_commits(host, body):
    await _example(host)
    await _install(host, change=body)
    result = await _command(host, "add actual")
    if body.startswith("return"):
        assert result == {"error": "UNCOMMITTED_RESULT"}
        assert "tags" not in _disk(host.store)
    else:
        assert result == {"tags": ["actual"], "changed": True}
        assert _disk(host.store)["tags"] == ["actual"]


async def test_action_redirection_is_isolated_and_target_fields_are_rejected(host):
    await _example(host)
    await _install(host, change='return await next_handler(Event(event.event_type, {"tag": "redirected", "action": "remove"}))')
    assert await _command(host, "add original") == {"tags": ["original"], "changed": True}
    assert _disk(host.store)["tags"] == ["original"]


async def test_direct_trigger_cannot_forge_a_write_frame(host):
    from openjiuwen.core.common.exception.errors import ValidationError
    with pytest.raises(ValidationError):
        await host.instance.bus.trigger(Event("session.tag", {"tag": "x", "action": "add"}), host.store.context)
    assert _disk(host.store) == host.store.original


async def test_escaped_ops_and_child_task_cannot_write(host):
    await _example(host)
    captured = []
    # Install a managed caller through the real example, then capture its Ops at the service boundary.
    original = host.instance.tags._context
    def context(ops):
        captured.append(ops)
        return original(ops)
    host.instance.tags._context = context
    assert await _command(host, "add x") == {"tags": ["x"], "changed": True}
    with pytest.raises(SessionTagError, match="UNBOUND_INVOCATION"):
        await host.instance.tags.tag(captured[0], "escaped")
    assert _disk(host.store)["tags"] == ["x"]


async def test_child_task_and_recursive_ops_cannot_reenter_the_write(host):
    await _example(host)
    await _install(host, change='''import asyncio
from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
try:
    await asyncio.create_task(ops.session.tag("child"))
except SessionTagError as error:
    assert error.code == "UNBOUND_INVOCATION"
else:
    raise AssertionError("child invocation escaped its task")
try:
    await ops.session.tag("recursive")
except SessionTagError as error:
    assert error.code == "TAG_REENTRANT"
else:
    raise AssertionError("recursive mutation was accepted")
return await next_handler(event)''')
    assert await _command(host, "add real") == {"tags": ["real"], "changed": True}
    assert _disk(host.store)["tags"] == ["real"]


async def test_recursive_query_is_rejected_and_a_later_query_still_works(host):
    await _example(host)
    await _install(host, read='''from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
try:
    await ops.session.tags()
except SessionTagError as error:
    assert error.code == "TAG_REENTRANT"
else:
    raise AssertionError("recursive query was accepted")
return await next_handler(event)''')
    assert await _command(host, "read") == {"tags": []}
    assert await _command(host, "read") == {"tags": []}


async def test_query_denial_is_distinct_from_empty_labels(host):
    await _example(host)
    await _install(host, read='return {"deny": "private labels"}')
    assert await _command(host, "read") == {"error": "DENIED"}
    assert _disk(host.store) == host.store.original


async def test_cancel_before_core_does_not_write(host):
    await _example(host)
    entered = asyncio.Event()
    release = asyncio.Event()
    async def pause(event, ops, next_handler):
        entered.set()
        await release.wait()
        return await next_handler(event)
    host.instance.bus.register_event_handler("session.tag", pause, {}, HandlerLevel.BUILTIN)
    task = asyncio.create_task(_command(host, "add never"))
    await asyncio.wait_for(entered.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _disk(host.store) == host.store.original
    assert current_tag_frame() is None


def test_storage_failure_is_explicit_and_does_not_claim_success(storage, monkeypatch):
    def fail(source, target):
        raise OSError("private path should not escape")
    monkeypatch.setattr(sm, "_atomic_replace", fail)
    with pytest.raises(SessionTagError, match="TAG_WRITE_FAILED") as failure:
        update_session_tag(storage.context, "x", "add")
    assert failure.value.__cause__ is None
    assert _disk(storage) == storage.original


def test_transient_windows_replacement_denial_reuses_existing_retry(storage, monkeypatch):
    replace = sm.os.replace
    attempts = []
    def sharing_window(source, target):
        attempts.append(target)
        if len(attempts) == 1:
            raise PermissionError("transient sharing violation")
        return replace(source, target)
    monkeypatch.setattr(sm.os, "replace", sharing_window)
    assert update_session_tag(storage.context, "retried", "add") == {"tags": ["retried"], "changed": True}
    assert len(attempts) == 2
    assert _disk(storage)["tags"] == ["retried"]


def test_corrupt_json_and_escaping_metadata_path_fail(storage, monkeypatch):
    storage.path.write_text("broken", encoding="utf-8")
    with pytest.raises(SessionTagError, match="TAG_READ_FAILED"):
        read_session_tags(storage.context)
    storage.path.write_text(json.dumps(storage.original), encoding="utf-8")
    resolve = Path.resolve
    def escaping(path, *args, **kwargs):
        if path == storage.path:
            return storage.path.parent.parent / "foreign.json"
        return resolve(path, *args, **kwargs)
    monkeypatch.setattr(Path, "resolve", escaping)
    with pytest.raises(SessionTagError, match="TAG_ACCESS_DENIED"):
        read_session_tags(storage.context)


def test_fresh_process_reads_persisted_labels_without_package_memory(storage):
    update_session_tag(storage.context, "persisted", "add")
    script = '''import json, sys
from pathlib import Path
from openjiuwen.core.events import SessionContext
from jiuwenswarm.common import utils
from jiuwenswarm.server.runtime.session import lifecycle, session_history, session_metadata
from jiuwenswarm.server.runtime.session.session_tags import read_session_tags
root = Path(sys.argv[1])
for module in (utils, lifecycle, session_history, session_metadata):
    module.get_agent_sessions_dir = lambda: root
print("TAGS_RECEIPT=" + json.dumps(read_session_tags(SessionContext("session-a", metadata={"channel_id":"web", "user_id":"alice"}))))
'''
    result = subprocess.run([sys.executable, "-X", "utf8", "-c", script, str(storage.root)],
                            capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    receipt = next(line.split("=", 1)[1] for line in result.stdout.splitlines() if line.startswith("TAGS_RECEIPT="))
    assert json.loads(receipt) == ["persisted"]
    assert _disk(storage)["tags"] == ["persisted"]


def test_two_independent_tag_writer_processes_preserve_both_additions(storage):
    script = '''import json, sys
from pathlib import Path
from openjiuwen.core.events import SessionContext
from jiuwenswarm.common import utils
from jiuwenswarm.server.runtime.session import lifecycle, session_history, session_metadata
from jiuwenswarm.server.runtime.session.session_tags import update_session_tag
root = Path(sys.argv[1])
for module in (utils, lifecycle, session_history, session_metadata):
    module.get_agent_sessions_dir = lambda: root
print("TAG_READY", flush=True)
sys.stdin.readline()
result = update_session_tag(SessionContext("session-a", metadata={"channel_id":"web", "user_id":"alice"}), sys.argv[2], "add")
print("TAG_RESULT=" + json.dumps(result), flush=True)
'''
    processes = []
    try:
        for label in ("process-one", "process-two"):
            process = subprocess.Popen([sys.executable, "-X", "utf8", "-c", script, str(storage.root), label],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding="utf-8")
            processes.append(process)
            assert process.stdout.readline().strip() == "TAG_READY"
        for process in processes:
            process.stdin.write("go\n")
            process.stdin.flush()
        for process in processes:
            output, error = process.communicate(timeout=30)
            assert process.returncode == 0, error
            receipt = next(line.split("=", 1)[1] for line in output.splitlines() if line.startswith("TAG_RESULT="))
            assert json.loads(receipt)["changed"] is True
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=5)
    assert set(_disk(storage)["tags"]) == {"process-one", "process-two"}
    assert {key: value for key, value in _disk(storage).items() if key != "tags"} == storage.original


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


async def test_cancelled_accepted_write_is_drained_before_frame_release(host, monkeypatch):
    from jiuwenswarm.extensions_v2.session_tags import dispatch
    await _example(host)
    entered, release = threading.Event(), threading.Event()
    original = dispatch.update_session_tag
    def blocked(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(dispatch, "update_session_tag", blocked)
    task = asyncio.create_task(_command(host, "add committed"))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _disk(host.store)["tags"] == ["committed"]
    assert current_tag_frame() is None


@pytest.mark.parametrize("entry", ["process_message", "execute_message", "process_message_stream"])
@pytest.mark.parametrize("user_id", ["alice", "bob"])
async def test_native_request_supplies_context_and_cannot_spoof_owner(host, entry, user_id):
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.session.history_context import bound_history_context
    await _example(host)
    class CommandOnlyFacade(JiuWenSwarm):
        def __init__(self, adapter):
            self.command_adapter = adapter
        async def _process_message(self, request, *, schedule_session):
            output = await self.command_adapter._handle_slash_command(
                request.params["query"], request.session_id, "agent", request.channel_id,
            )
            return AgentResponse(request.request_id, request.channel_id, payload=output)
        async def _process_message_stream(self, request):
            response = await self._process_message(request, schedule_session=False)
            yield AgentResponseChunk(request.request_id, request.channel_id, payload=response.payload)
    adapter = JiuWenSwarmDeepAdapter()
    native = AsyncMock(return_value={"output": "native fallback"})
    adapter._handle_native_slash_command = native
    facade = CommandOnlyFacade(adapter)
    receipts = []
    for args in ("add 待处理", "read", "remove 待处理", "read"):
        request = AgentRequest("native-tags", session_id="session-a", channel_id="web", user_id=user_id,
                               params={"query": "/session_tag " + args, "user_id": "alice", "channel_id": "tui"})
        if entry == "process_message_stream":
            chunks = [chunk async for chunk in facade.process_message_stream(request)]
            payload = chunks[-1].payload
        else:
            payload = (await getattr(facade, entry)(request)).payload
        receipts.append(json.loads(payload["output"]))
    native.assert_not_awaited()
    if user_id == "alice":
        assert receipts == [{"tags": ["待处理"], "changed": True}, {"tags": ["待处理"]},
                            {"tags": [], "changed": True}, {"tags": []}]
        assert _disk(host.store)["tags"] == []
    else:
        assert receipts == [{"error": "TAG_ACCESS_DENIED"}] * 4
        assert _disk(host.store) == host.store.original
    assert bound_history_context("session-a") is None
    (host.tmp / "native-tags-receipt.json").write_text(json.dumps({
        "entry": entry, "user": user_id, "results": receipts, "disk": _disk(host.store),
        "native_fallback_calls": native.await_count,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
