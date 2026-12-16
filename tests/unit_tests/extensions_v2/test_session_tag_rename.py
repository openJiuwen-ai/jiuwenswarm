# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Atomic rename, policy boundaries and native plugin session binding."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.extensions_v2.event_types.session_tags import SessionTagError
from jiuwenswarm.server.runtime.session import session_metadata as sm
from jiuwenswarm.server.runtime.session.session_tags import update_session_tag
from .management.support import write_package
from .test_session_tags import host, storage, _command, _disk, _example, _install


def _seed(storage, labels):
    storage.path.write_text(json.dumps({**storage.original, "tags": labels}, ensure_ascii=False), encoding="utf-8")


def test_rename_publishes_one_complete_replacement_at_the_original_position(storage, monkeypatch):
    _seed(storage, ["first", "old", "last"])
    replace = sm.os.replace
    publications = []
    def publish(source, target):
        if Path(target) == storage.path:
            publications.append((_disk(storage), json.loads(Path(source).read_text(encoding="utf-8"))))
        return replace(source, target)
    monkeypatch.setattr(sm.os, "replace", publish)
    assert update_session_tag(storage.context, "old", "rename", new_tag="new") == {
        "tags": ["first", "new", "last"], "changed": True,
    }
    assert len(publications) == 1
    assert publications[0] == (
        {**storage.original, "tags": ["first", "old", "last"]},
        {**storage.original, "tags": ["first", "new", "last"]},
    )
    assert _disk(storage) == {**storage.original, "tags": ["first", "new", "last"]}


def test_rename_at_capacity_does_not_need_a_spare_slot(storage):
    labels = [str(index) for index in range(32)]
    _seed(storage, labels)
    result = update_session_tag(storage.context, "15", "rename", new_tag="replacement")
    assert result == {"tags": [*labels[:15], "replacement", *labels[16:]], "changed": True}
    assert len(_disk(storage)["tags"]) == 32


def test_same_normalized_name_is_a_noop_without_file_replacement(storage):
    _seed(storage, ["é", "other"])
    before = storage.path.read_bytes()
    assert update_session_tag(storage.context, " e\u0301 ", "rename", new_tag=" é ") == {
        "tags": ["é", "other"], "changed": False,
    }
    assert storage.path.read_bytes() == before


@pytest.mark.parametrize(("source", "target", "code"), [
    ("missing", "new", "TAG_NOT_FOUND"),
    ("missing", "missing", "TAG_NOT_FOUND"),
    ("old", "occupied", "TAG_ALREADY_EXISTS"),
])
def test_missing_source_or_duplicate_target_never_changes_metadata(storage, source, target, code):
    _seed(storage, ["old", "occupied"])
    before = storage.path.read_bytes()
    with pytest.raises(SessionTagError, match=code):
        update_session_tag(storage.context, source, "rename", new_tag=target)
    assert storage.path.read_bytes() == before


@pytest.mark.parametrize(("action", "target", "code"), [
    ("rename", None, "INVALID_TAG_INPUT"),
    ("rename", "", "INVALID_TAG"),
    ("rename", " " * 4, "INVALID_TAG"),
    ("rename", "x" * 65, "INVALID_TAG"),
    ("rename", "bad\nname", "INVALID_TAG"),
    ("rename", 1, "INVALID_TAG"),
    ("add", "unexpected", "INVALID_TAG_INPUT"),
    ("remove", "unexpected", "INVALID_TAG_INPUT"),
    ("modify", "new", "INVALID_TAG_ACTION"),
])
def test_operation_specific_parameters_are_validated_before_writing(storage, action, target, code):
    _seed(storage, ["old"])
    before = storage.path.read_bytes()
    with pytest.raises(SessionTagError, match=code):
        update_session_tag(storage.context, "old", action, new_tag=target)
    assert storage.path.read_bytes() == before


def test_rename_failure_leaves_the_original_label_and_complete_metadata(storage, monkeypatch):
    _seed(storage, ["old", "keep"])
    before = storage.path.read_bytes()
    def fail(source, target):
        raise OSError("controlled publication failure")
    monkeypatch.setattr(sm, "_atomic_replace", fail)
    with pytest.raises(SessionTagError, match="TAG_WRITE_FAILED"):
        update_session_tag(storage.context, "old", "rename", new_tag="new")
    assert storage.path.read_bytes() == before


def test_competing_renames_have_one_winner_and_cannot_lose_unrelated_labels(storage):
    _seed(storage, ["old", "keep"])
    barrier = threading.Barrier(2)
    def rename(target):
        barrier.wait(timeout=5)
        try:
            return update_session_tag(storage.context, "old", "rename", new_tag=target)
        except SessionTagError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(rename, ["new-a", "new-b"]))
    successes = [value for value in results if isinstance(value, dict)]
    assert len(successes) == 1 and successes[0]["changed"] is True
    assert [value for value in results if isinstance(value, str)] == ["TAG_NOT_FOUND"]
    assert _disk(storage)["tags"] == successes[0]["tags"]
    assert _disk(storage)["tags"] in (["new-a", "keep"], ["new-b", "keep"])


@pytest.mark.parametrize("mode", ["sync", "queued", "fallback"])
def test_stale_chat_snapshots_cannot_resurrect_the_old_name(storage, mode):
    _seed(storage, ["old"])
    stale = {**storage.original, "tags": ["old"], "title": "chat update"}
    if mode == "queued":
        sm._enqueue_write("session-a", stale)
    elif mode == "fallback":
        sm._METADATA_QUEUE.put_nowait(("occupied", {}, None))
    assert update_session_tag(storage.context, "old", "rename", new_tag="new")["changed"]
    if mode == "queued":
        session, value, options = sm._METADATA_QUEUE.get_nowait()
        sm._write_metadata_sync(session, value, options)
        sm._METADATA_QUEUE.task_done()
    elif mode == "fallback":
        sm._enqueue_write("session-a", stale)
    else:
        sm._write_metadata_sync("session-a", stale)
    assert _disk(storage)["tags"] == ["new"]
    assert _disk(storage)["title"] == "chat update"


async def test_installed_example_supports_quoted_rename_and_existing_crud(host):
    await _example(host)
    assert await _command(host, "add 待 处理") == {"tags": ["待 处理"], "changed": True}
    assert await _command(host, 'rename "待 处理" "已 完成"') == {"tags": ["已 完成"], "changed": True}
    assert await _command(host, "read") == {"tags": ["已 完成"]}
    assert await _command(host, "remove 已 完成") == {"tags": [], "changed": True}
    assert _disk(host.store)["tags"] == []


@pytest.mark.parametrize("args", ['rename old', 'rename "broken', 'rename old new extra'])
async def test_example_rejects_ambiguous_or_missing_rename_arguments(host, args):
    await _example(host)
    assert await _command(host, args) == {"error": "EXPECTED_RENAME_OLD_AND_NEW"}
    assert _disk(host.store) == host.store.original


async def test_policy_can_adjust_the_new_name(host):
    _seed(host.store, ["old", "other"])
    await _example(host)
    await _install(host, change='return await next_handler(Event(event.event_type, {**event.event_input, "new_tag": "canonical"}))')
    assert await _command(host, "rename old requested") == {"tags": ["canonical", "other"], "changed": True}
    assert _disk(host.store)["tags"] == ["canonical", "other"]


@pytest.mark.parametrize(("rewritten", "tags"), [
    ('{**event.event_input, "tag": "other"}', ["old", "new"]),
    ('{"tag": event.event_input["tag"], "action": "remove"}', ["other"]),
    ('{**event.event_input, "session_id": "session-b"}', ["new", "other"]),
])
async def test_valid_rename_rewrites_and_invalid_fields_use_existing_core_rules(host, rewritten, tags):
    _seed(host.store, ["old", "other"])
    await _example(host)
    await _install(host, change='return await next_handler(Event(event.event_type, ' + rewritten + '))')
    assert await _command(host, "rename old new") == {"tags": tags, "changed": True}
    assert _disk(host.store)["tags"] == tags


@pytest.mark.parametrize(("body", "result", "tags"), [
    ('return {"deny": "reserved"}', {"error": "DENIED"}, ["old"]),
    ('return {"value": {"tags": ["custom"], "changed": True}}', {"tags": ["custom"], "changed": True}, ["old"]),
    ('await next_handler(event)\nreturn {"deny": "too late"}', {"error": "DENIED"}, ["new"]),
    ('await next_handler(event)\nreturn await next_handler(event)', {"error": "TAG_NOT_FOUND"}, ["new"]),
])
async def test_rename_results_follow_normal_handler_control_flow(host, body, result, tags):
    _seed(host.store, ["old"])
    await _example(host)
    await _install(host, change=body)
    assert await _command(host, "rename old new") == result
    assert _disk(host.store)["tags"] == tags


async def test_cancelled_rename_can_finish_in_the_existing_worker(host, monkeypatch):
    from jiuwenswarm.extensions_v2.event_handlers import session_tags as handlers
    _seed(host.store, ["old"])
    await _example(host)
    original = handlers.update_session_tag
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    def blocked(*args, **kwargs):
        entered.set()
        try:
            assert release.wait(5)
            return original(*args, **kwargs)
        finally:
            finished.set()
    monkeypatch.setattr(handlers, "update_session_tag", blocked)
    task = asyncio.create_task(_command(host, "rename old new"))
    assert await asyncio.to_thread(entered.wait, 5)
    assert _disk(host.store)["tags"] == ["old"]
    try:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 5)
    assert _disk(host.store)["tags"] == ["new"]


@pytest.mark.parametrize("entry", ["process_message", "execute_message", "process_message_stream"])
@pytest.mark.parametrize("user", ["alice", "bob"])
async def test_native_plugin_rename_observes_current_session_and_preserves_the_other(host, caplog, entry, user):
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.session.history_context import bound_history_context
    probe = '''import json, logging
class Probe:
    def register(self, registrar):
        registrar.register_event_handler("server.run_command", self.on_event, {"command":"session_tag"}, "user")
        registrar.register_event_handler("session.tag", self.on_event, {}, "user")
        registrar.register_event_handler("session.tags", self.on_event, {}, "user")
    async def on_event(self, event, ops, next_handler):
        logging.getLogger("jiuwenswarm.extensions.rename_probe").info("TAG_RENAME_BINDING %s", json.dumps({"event":event.event_type,"session_id":ops.session_context.session_id}))
        return await next_handler(event)
def create_extension():
    return Probe()
'''
    caplog.set_level("INFO", logger="jiuwenswarm.extensions.rename_probe")
    package = write_package(host.tmp / "source", package_id="tags.rename-probe", module_source=probe)
    assert (await host.instance.manager.install([package]))[0].status == "SUCCESS"
    await _example(host)
    common = {**host.store.original, "last_user_message_at": 123.0, "work_mode": "work", "type": "chat"}
    originals = {
        "session-a": {**common, "tags": ["A旧", "A保留"]},
        "session-b": {**common, "session_id": "session-b", "tags": ["B旧", "B保留"]},
    }
    for session, metadata in originals.items():
        path = host.store.root / session / "metadata.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")

    class CommandOnlyFacade(JiuWenSwarm):
        def __init__(self, adapter):
            self.adapter = adapter
        async def _process_message(self, request, *, schedule_session):
            value = await self.adapter._handle_slash_command(request.params["query"], request.session_id, "agent", request.channel_id)
            return AgentResponse(request.request_id, request.channel_id, payload=value)
        async def _process_message_stream(self, request):
            value = await self._process_message(request, schedule_session=False)
            yield AgentResponseChunk(request.request_id, request.channel_id, payload=value.payload)

    adapter = JiuWenSwarmDeepAdapter()
    fallback = AsyncMock(return_value={"output": "native fallback"})
    adapter._handle_native_slash_command = fallback
    facade = CommandOnlyFacade(adapter)
    expected = {session: list(value["tags"]) for session, value in originals.items()}
    receipts = []
    for session, args, labels in [
        ("session-a", "rename A旧 A新", ["A新", "A保留"]),
        ("session-b", "read", ["B旧", "B保留"]),
        ("session-b", "rename B旧 B新", ["B新", "B保留"]),
        ("session-a", "read", ["A新", "A保留"]),
    ]:
        offset = len(caplog.records)
        request = AgentRequest("rename-probe", session_id=session, channel_id="web", user_id=user,
                               params={"query": "/session_tag " + args, "session_id": "foreign", "user_id": "alice", "channel_id": "tui"})
        if entry == "process_message_stream":
            chunks = [chunk async for chunk in facade.process_message_stream(request)]
            payload = chunks[-1].payload
        else:
            payload = (await getattr(facade, entry)(request)).payload
        assert payload["source"] == "extension"
        value = json.loads(payload["output"])
        trace = [json.loads(record.getMessage().split("TAG_RENAME_BINDING ", 1)[1])
                 for record in caplog.records[offset:] if record.name == "jiuwenswarm.extensions.rename_probe"]
        assert all(record["session_id"] == session for record in trace)
        if user == "alice":
            assert len(trace) == 2
            assert value == ({"tags": labels, "changed": True} if args.startswith("rename") else {"tags": labels})
            expected[session] = labels
        else:
            assert len(trace) == 2 and value == {"error": "TAG_ACCESS_DENIED"}
        snapshots = {sid: json.loads((host.store.root / sid / "metadata.json").read_text(encoding="utf-8")) for sid in originals}
        assert all(snapshots[sid] == {**originals[sid], "tags": expected[sid]} for sid in originals)
        assert bound_history_context(session) is None
        receipts.append({"session_id": session, "args": args, "result": value, "plugin_contexts": trace, "disk": snapshots})
    fallback.assert_not_awaited()
    (host.tmp / "native-rename-receipt.json").write_text(json.dumps({
        "entry": entry, "user": user, "receipts": receipts, "fallback_calls": 0,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
