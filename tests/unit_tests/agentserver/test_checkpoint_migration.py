# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import base64
import json
import os
import pickle
import sqlite3
import sys
import time

import pytest

from openjiuwen.core.foundation.llm import AssistantMessage, ModelClientConfig, ModelRequestConfig, UserMessage
from openjiuwen.core.foundation.llm.schema.message import ToolMessage
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.graph.store import GraphState
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.jsonl import JsonlCheckpointer, JsonlCheckpointerOptions, SessionFileLock
from openjiuwen.core.session.checkpointer.step_storage import StepResume
from openjiuwen.core.single_agent import AgentCard, create_agent_session
from openjiuwen.core.single_agent.agents.react_agent import ReActAgent, ReActAgentConfig

from jiuwenswarm.agents.harness.common import session_ops_service
from jiuwenswarm.cli.checkpoint_migrate import main as migrate_cli
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.utils import load_yaml_dict
from jiuwenswarm.server.handlers import session as session_handlers
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_db
from jiuwenswarm.server.runtime.agent_adapter.deep import checkpoint_migration
from jiuwenswarm.server.runtime.agent_adapter import interface_deep
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

SID = "session_default"
CARD = AgentCard(id="main_agent")
CID = "default_context_id"


@pytest.fixture(autouse=True)
def _isolate_checkpointers(monkeypatch):
    monkeypatch.setenv("CHECKPOINT_TYPE", "jsonl")
    for name in ("CHECKPOINT_JSONL_ROOT", "CHECKPOINT_MIGRATION_MODE", "CHECKPOINT_MIGRATION_LOCK_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(checkpoint_db, "get_config", dict)
    original = CheckpointerFactory.get_checkpointer()
    checkpoint_db.reset_shared_checkpoint_for_tests()
    yield
    checkpoint_db.reset_shared_checkpoint_for_tests()
    CheckpointerFactory.set_default_checkpointer(original)


def _round(user, assistant, identity):
    return [
        UserMessage(content=user, metadata={"context_message_id": f"{identity}-q"}),
        AssistantMessage(content=assistant, metadata={"context_message_id": f"{identity}-a"}),
    ]


def _full_state(messages, **state):
    return {"agent_state": {}, "global_state": {
        **state,
        "context": {CID: {"messages": messages, "offload_messages": {}}},
    }}


def _sqlite_rows(conn, sessions, **state):
    conn.execute("CREATE TABLE kv_store (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    for sid, messages in sessions.items():
        blob = base64.b64encode(pickle.dumps(_full_state(messages, **state))).decode("ascii")
        prefix = f"{sid}:agent:{CARD.id}:agent_state_blobs"
        conn.executemany("INSERT INTO kv_store VALUES (?, ?)", [
            (f"{prefix}_dump_type", "pickle"),
            (prefix, "__BYTES__:" + blob),
        ])
    conn.commit()


def _seed_legacy(root, messages, **state):
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "checkpoint.db")) as conn:
        _sqlite_rows(conn, {SID: messages}, **state)


def _tenant_adapter(root, service="tenant", agent="agent"):
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._checkpointer = None
    adapter._checkpoint_init_lock = asyncio.Lock()
    adapter._stream_event_rail = None
    adapter._user_workspace_dir = root
    adapter._env_service_id = adapter._service_id = service
    adapter._env_agent_id = adapter._agent_id = agent
    return adapter


async def _seed_jsonl(root, messages, *, sid=SID, step=False):
    cp = JsonlCheckpointer(JsonlCheckpointerOptions(root=root))
    try:
        session = create_agent_session(session_id=sid, card=CARD)
        session._inner.state().set_state(_full_state(messages, retained="JSONL"))
        if step:
            await cp.save_agent_step(session._inner, 0, query="pending")
        else:
            await cp.post_agent_execute(session._inner)
    finally:
        await cp.close()


async def _shared(root, monkeypatch):
    monkeypatch.setattr(checkpoint_db, "get_checkpoint_dir", lambda: root)
    return await checkpoint_db.ensure_persistent_checkpointer()


async def _restored(cp, sid=SID):
    session = create_agent_session(session_id=sid, card=CARD)
    await cp.pre_agent_execute(session._inner, None)
    return session


def _messages(session):
    return [m.content for m in session.get_state("context")[CID]["messages"]]


def _statuses(root, mode="startup"):
    path = root / ".migration" / f"{mode}-report.json"
    return {item["session_id"]: item for item in json.loads(path.read_text(encoding="utf-8"))["sessions"]}


def _agent(monkeypatch):
    agent = ReActAgent(card=CARD).configure(ReActAgentConfig(
        model_config_obj=ModelRequestConfig(model_name="mock-model"),
        model_client_config=ModelClientConfig(
            client_provider="OpenAI", api_key="mock", api_base="http://mock.invalid", verify_ssl=False,
        ),
        prompt_template=[{"role": "system", "content": "Test assistant"}],
    ))
    invoke = AsyncMock(return_value=AssistantMessage(content="mock reply", finish_reason="stop"))
    monkeypatch.setattr(agent, "_get_llm", lambda: SimpleNamespace(invoke=invoke))
    return agent, invoke


async def test_legacy_database_published_after_inspection_is_migrated(tmp_path):
    inspected = await asyncio.to_thread(checkpoint_db.inspect_default_jsonl, tmp_path)
    _seed_legacy(tmp_path, _round("before hook", "restored", "old"))
    cp = await checkpoint_db.prepare_default_jsonl(inspected)
    try:
        session = await _restored(cp)
        try:
            assert _messages(session) == ["before hook", "restored"]
            assert SID in _statuses(tmp_path)
        finally:
            await session.close_stream()
    finally:
        await cp.close()


async def test_live_jsonl_never_silently_skips_new_legacy_source(monkeypatch, tmp_path):
    inspected = await asyncio.to_thread(checkpoint_db.inspect_default_jsonl, tmp_path)
    cp = await checkpoint_db.prepare_default_jsonl(inspected)
    try:
        _seed_legacy(tmp_path, _round("old", "restored", "old"))
        with pytest.raises(checkpoint_db.CheckpointMigrationError, match="restart to migrate"):
            await checkpoint_db.prepare_default_jsonl(inspected)
        monkeypatch.setenv("CHECKPOINT_MIGRATION_MODE", "off")
        assert await checkpoint_db.prepare_default_jsonl(inspected) is cp
    finally:
        await cp.close()


async def test_restored_legacy_path_blocks_existing_root(monkeypatch, tmp_path):
    root = tmp_path / "current"
    cp = await _shared(root, monkeypatch)
    restored = tmp_path / "restored"
    _seed_legacy(restored, _round("old", "restored", "old"))
    # Simulate the resolved source changing after the host restores a link.
    monkeypatch.setattr(checkpoint_db, "legacy_sqlite_path", lambda base: restored / "checkpoint.db")
    try:
        with pytest.raises(checkpoint_db.CheckpointMigrationError):
            await checkpoint_db.prepare_default_jsonl()
        with pytest.raises(checkpoint_db.CheckpointMigrationError, match="restart to migrate"):
            await checkpoint_db.ensure_persistent_checkpointer()
    finally:
        await cp.close()


@pytest.mark.parametrize("mode", ["startup", "verify"])
async def test_late_database_blocks_dispatch_and_both_caches(monkeypatch, tmp_path, mode):
    from jiuwenswarm.common.e2a.wire_codec import parse_agent_server_wire_unary
    from jiuwenswarm.server import pipeline

    monkeypatch.setenv("CHECKPOINT_MIGRATION_MODE", mode)
    root = tmp_path / ".checkpoint"
    cp = await _shared(root, monkeypatch)
    adapter = _tenant_adapter(tmp_path, "default", "default")
    await adapter.set_checkpoint()
    assert adapter._checkpointer is cp
    _seed_legacy(root, _round("old", "restored", "old"))
    request = AgentRequest(
        request_id="late", session_id=SID, channel_id="officeclaw", req_method=ReqMethod.CHAT_SEND,
        is_stream=True, params={"mode": "flash", "query": "continue"},
    )
    ctx = SimpleNamespace(request=request, services=SimpleNamespace(session_stream_tasks={}),
                          sink=SimpleNamespace(send_wire=AsyncMock()))
    dispatch = AsyncMock(return_value=True)
    monkeypatch.setattr(pipeline, "dispatch_with_context", dispatch)
    monkeypatch.setattr(pipeline, "_trigger_before_chat_request_hook", AsyncMock())
    try:
        await pipeline.dispatch_parsed_request(ctx, request)
        dispatch.assert_not_awaited()
        assert not ctx.services.session_stream_tasks
        payload = parse_agent_server_wire_unary(ctx.sink.send_wire.await_args.args[0]).payload
        assert "restart to migrate" in payload["error"]
        assert str(root) not in payload["error"]
        with pytest.raises(checkpoint_db.CheckpointMigrationError, match="restart to migrate"):
            await checkpoint_db.ensure_persistent_checkpointer()
        with pytest.raises(checkpoint_db.CheckpointMigrationError, match="restart to migrate"):
            await adapter.set_checkpoint()
        with pytest.raises(checkpoint_db.CheckpointMigrationError, match="restart to migrate"):
            adapter._get_adapter_checkpointer()
        other = _tenant_adapter(tmp_path / "other")
        await other.set_checkpoint()
        await other._checkpointer.close()
        monkeypatch.setenv("CHECKPOINT_MIGRATION_MODE", "off")
        await pipeline.dispatch_parsed_request(ctx, request)
        dispatch.assert_awaited_once()
        assert not ctx.services.session_stream_tasks
        assert await checkpoint_db.ensure_persistent_checkpointer() is cp
    finally:
        await cp.close()


async def test_sqlite_history_reaches_the_first_model_call_after_upgrade(monkeypatch, tmp_path):
    _seed_legacy(tmp_path, _round("make the poster", "poster saved", "old"))
    cp = await _shared(tmp_path, monkeypatch)
    try:
        agent, model = _agent(monkeypatch)
        sid_session = create_agent_session(session_id=SID, card=CARD)
        await sid_session.pre_run(inputs=None)
        deep = SimpleNamespace(react_agent=agent, _interaction_session=sid_session)
        # Disk history disagrees with the authoritative migrated checkpoint.
        monkeypatch.setattr(session_ops_service, "history_exists", lambda _sid: True)
        history = AsyncMock()
        monkeypatch.setattr(session_ops_service, "load_history_records", history)
        assert await session_ops_service.warmup_session_context(deep_agent=deep, session_id=SID)
        history.assert_not_called()
        response = await agent.invoke({"query": "Where is the poster?"}, session=sid_session)
        assert response["result_type"] == "answer"
        payload = model.await_args.kwargs["messages"]
        assert [m.content for m in payload if m.role != "system"] == [
            "make the poster", "poster saved", "Where is the poster?",
        ]
        assert _statuses(tmp_path)[SID]["status"] == "imported"
    finally:
        await cp.close()


async def test_wal_merge_existing_jsonl_repeat_and_delete(monkeypatch, tmp_path):
    db = tmp_path / "checkpoint.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        _sqlite_rows(conn, {
            SID: _round("same question", "old reply", "old"),
            f"{SID}_sub_artist": _round("subagent question", "subagent reply", "sub"),
        })
        for path in (db, db.with_name("checkpoint.db-wal")):
            os.utime(path, (time.time() - 60, time.time() - 60))
        await _seed_jsonl(tmp_path, _round("same question", "new reply", "new"))
        await _seed_jsonl(tmp_path, _round("unrelated", "untouched", "other"), sid="other")
        active = tmp_path / f"{SID}.jsonl"
        before = active.read_bytes()
        untouched = (tmp_path / "other.jsonl").read_bytes()
        source = {p.name: p.read_bytes() for p in tmp_path.glob("checkpoint.db*")}
        cp = await _shared(tmp_path, monkeypatch)
        try:
            restored = await _restored(cp)
            assert _messages(restored) == ["same question", "old reply", "same question", "new reply"]
            assert restored.get_state("retained") == "JSONL"
            assert await cp.session_exists(f"{SID}_sub_artist")
            assert _messages(await _restored(cp, f"{SID}_sub_artist")) == ["subagent question", "subagent reply"]
        finally:
            await cp.close()
        migrated = active.read_bytes()
        assert migrated != before and migrated.count(b"\n") == 1
        assert [path.read_bytes() for path in (tmp_path / ".migration").glob("*.backup.jsonl")] == [before]
        assert (tmp_path / "other.jsonl").read_bytes() == untouched
        assert {p.name: p.read_bytes() for p in tmp_path.glob("checkpoint.db*")} == source

        checkpoint_db.reset_shared_checkpoint_for_tests()
        cp = await _shared(tmp_path, monkeypatch)
        try:
            assert active.read_bytes() == migrated
            assert _statuses(tmp_path)[SID]["status"] == "already_completed"
            await cp.release(SID)
        finally:
            await cp.close()

        checkpoint_db.reset_shared_checkpoint_for_tests()
        cp = await _shared(tmp_path, monkeypatch)
        try:
            assert not await cp.session_exists(SID)
            assert _statuses(tmp_path)[SID]["status"] == "deleted"
        finally:
            await cp.close()


async def test_verify_holds_ready_barrier_and_does_not_publish(monkeypatch, tmp_path):
    _seed_legacy(tmp_path, _round("old", "answer", "old"))
    monkeypatch.setattr(checkpoint_db, "get_config", lambda: {"checkpointer": {"migration": {"mode": "off"}}})
    monkeypatch.setenv("CHECKPOINT_MIGRATION_MODE", "verify")
    ledger = tmp_path / ".migration"
    ledger.mkdir()
    with SessionFileLock(ledger / "root.lock", "migration"):
        initializing = asyncio.create_task(_shared(tmp_path, monkeypatch))
        await asyncio.sleep(0.15)
        assert not initializing.done()
        assert not checkpoint_db._PERSISTENT_CHECKPOINTER_READY
    cp = await asyncio.wait_for(initializing, timeout=10)
    try:
        assert _statuses(tmp_path, "verify")[SID]["status"] == "would_import"
        assert not (tmp_path / f"{SID}.jsonl").exists()
        assert not (ledger / "sessions").exists()
    finally:
        await cp.close()


async def test_tenant_migration_timeout_stays_unready_and_does_not_fall_back(monkeypatch, tmp_path):
    root = tmp_path / ".checkpoint"
    _seed_legacy(root, _round("old", "reply", "old"))
    monkeypatch.setenv("CHECKPOINT_MIGRATION_LOCK_TIMEOUT_SECONDS", "0.05")
    fallback = AsyncMock()
    monkeypatch.setattr(interface_deep, "ensure_persistent_checkpointer", fallback)
    ledger = root / ".migration"
    ledger.mkdir()
    adapter = _tenant_adapter(tmp_path)
    with SessionFileLock(ledger / "root.lock", "migration"):
        with pytest.raises(checkpoint_db.CheckpointMigrationError, match="timed out after 0.05s"):
            await asyncio.wait_for(adapter.set_checkpoint(), timeout=2)
        assert adapter._checkpointer is None
        assert not (root / f"{SID}.jsonl").exists()
        fallback.assert_not_awaited()
    await adapter.set_checkpoint()
    try:
        assert _messages(await _restored(adapter._checkpointer)) == ["old", "reply"]
    finally:
        await adapter._checkpointer.close()


async def test_unreadable_source_reports_error_and_shared_root_stays_unready(monkeypatch, tmp_path):
    (tmp_path / "checkpoint.db").write_bytes(b"invalid SQLite data")
    with pytest.raises(checkpoint_db.CheckpointMigrationError, match="cannot read legacy checkpoint"):
        await _shared(tmp_path, monkeypatch)
    assert not checkpoint_db._PERSISTENT_CHECKPOINTER_READY
    report = json.loads((tmp_path / ".migration" / "startup-report.json").read_text(encoding="utf-8"))
    assert "source_error" in report


async def test_two_processes_share_root_and_publish_once(tmp_path):
    _seed_legacy(tmp_path, _round("old", "reply", "old"))
    script = """
import json
from pathlib import Path
import sys
from jiuwenswarm.server.runtime.agent_adapter.deep.checkpoint_migration import _migrate_root
root = Path(sys.argv[1])
result = Path(sys.argv[2])
result.with_suffix(".ready").touch()
result.write_text(json.dumps(_migrate_root(root, root / "checkpoint.db", "startup", 15)), encoding="utf-8")
"""
    ledger = tmp_path / ".migration"
    ledger.mkdir()
    processes = []
    reports = [tmp_path / "one.json", tmp_path / "two.json"]
    try:
        with SessionFileLock(ledger / "root.lock", "migration"):
            for report in reports:
                processes.append(await asyncio.create_subprocess_exec(
                    sys.executable, "-c", script, str(tmp_path), str(report),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                ))
            async with asyncio.timeout(25):
                while not all(report.with_suffix(".ready").exists() for report in reports):
                    await asyncio.sleep(0.05)
            assert not (tmp_path / f"{SID}.jsonl").exists()
        for process in processes:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
            assert process.returncode == 0, stderr.decode(errors="replace")
        statuses = [json.loads(report.read_text(encoding="utf-8"))["sessions"][0]["status"] for report in reports]
        assert sorted(statuses) == ["already_completed", "imported"]
        assert (tmp_path / f"{SID}.jsonl").read_bytes().count(b"\n") == 1
    finally:
        for process in processes:
            if process.returncode is None:
                process.kill()
                await process.wait()


@pytest.mark.parametrize("value", ["unknown", {"mode": "invalid"}, {"lock_timeout_seconds": "nan"}])
async def test_invalid_migration_configuration_never_creates_a_ready_jsonl(monkeypatch, tmp_path, value):
    _seed_legacy(tmp_path, _round("old", "reply", "old"))
    monkeypatch.setattr(checkpoint_db, "get_config", lambda: {"checkpointer": {"migration": value}})
    with pytest.raises(ValueError, match="migration"):
        await checkpoint_db.create_or_reuse_checkpointer("jsonl", {"root": str(tmp_path)})
    assert not (tmp_path / f"{SID}.jsonl").exists()


@pytest.mark.parametrize("backend", ["persistence", "in_memory"])
async def test_non_jsonl_never_validates_migration_settings(monkeypatch, tmp_path, backend):
    _seed_legacy(tmp_path, _round("old", "reply", "old"))
    monkeypatch.setenv("CHECKPOINT_TYPE", backend)
    monkeypatch.setenv("CHECKPOINT_MIGRATION_MODE", "invalid")
    cp = await _shared(tmp_path, monkeypatch)
    assert cp is not None
    assert not (tmp_path / ".migration").exists()
    await checkpoint_db.close_owned_sqlite_checkpointers()


@pytest.mark.parametrize("kind", ["env", "yaml"])
async def test_root_override_uses_original_shared_sqlite_source(monkeypatch, tmp_path, kind):
    source, target = tmp_path / "old" / ".checkpoint", tmp_path / "jsonl"
    _seed_legacy(source, _round("old", "reply", "old"))
    if kind == "env":
        monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(target))
    else:
        monkeypatch.setattr(checkpoint_db, "get_config", lambda: {"checkpointer": {"conf": {"root": str(target)}}})
    target.mkdir()
    (target / f"{SID}.jsonl").touch()
    cp = await _shared(source, monkeypatch)
    try:
        assert _messages(await _restored(cp)) == ["old", "reply"]
        assert not (source / f"{SID}.jsonl").exists()
        assert _statuses(target)[SID]["status"] == "imported"
        assert [p.stat().st_size for p in (target / ".migration").glob("*.backup.jsonl")] == [0]
    finally:
        await cp.close()


async def test_root_override_tenant_delete_before_import_does_not_revive(monkeypatch, tmp_path):
    workspace = tmp_path / "tenant"
    _seed_legacy(workspace / ".checkpoint", _round("old", "reply", "old"))
    override = tmp_path / "jsonl"
    monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(override))
    monkeypatch.setenv("CHECKPOINT_MIGRATION_MODE", "off")
    adapter = _tenant_adapter(workspace)
    await adapter.set_checkpoint()
    try:
        await adapter._checkpointer.release(SID)
    finally:
        await adapter._checkpointer.close()
    checkpoint_db.reset_shared_checkpoint_for_tests()
    monkeypatch.delenv("CHECKPOINT_MIGRATION_MODE")
    adapter = _tenant_adapter(workspace)
    await adapter.set_checkpoint()
    try:
        assert not await adapter._checkpointer.session_exists(SID)
        assert _statuses(override / "tenant" / "agent")[SID]["status"] == "deleted"
    finally:
        await adapter._checkpointer.close()


async def test_root_override_verifies_filesystem_offload_in_origin_workspace(monkeypatch, tmp_path):
    workspace = tmp_path / "original" / "tenant"
    offload = workspace / "context" / f"{SID}_context" / "offload" / "result.json"
    offload.parent.mkdir(parents=True)
    offload.write_text('{"offload_handle":"result","messages":[]}', encoding="utf-8")
    messages = _round("old", f"[[OFFLOAD: handle=result, type=filesystem, path={offload}]]", "old")
    _seed_legacy(workspace / ".checkpoint", messages)
    monkeypatch.setenv("CHECKPOINT_JSONL_ROOT", str(tmp_path / "jsonl"))
    adapter = _tenant_adapter(workspace)
    await adapter.set_checkpoint()
    try:
        assert _messages(await _restored(adapter._checkpointer)) == [msg.content for msg in messages]
    finally:
        await adapter._checkpointer.close()


@pytest.mark.parametrize("inside", [True, False])
def test_verify_relative_source_checks_offload_workspace(tmp_path, monkeypatch, inside):
    workspace = tmp_path / "tenant"
    root = tmp_path / "target"
    offload_root = workspace if inside else tmp_path / "other"
    offload = offload_root / "context" / f"{SID}_context" / "offload" / "result.json"
    offload.parent.mkdir(parents=True)
    offload.write_text('{"offload_handle":"result","messages":[]}', encoding="utf-8")
    messages = _round("old", f"[[OFFLOAD: handle=result, type=filesystem, path={offload}]]", "old")
    _seed_legacy(workspace / ".checkpoint", messages)
    monkeypatch.chdir(tmp_path)
    source = (workspace / ".checkpoint" / "checkpoint.db").relative_to(tmp_path)
    report = checkpoint_migration.run_offline_migration(root, source, "verify")
    assert report["sessions"][0]["status"] == ("would_import" if inside else "conflict")
    assert not root.exists()


def test_cli_dry_runs_are_read_only_and_apply_does_not_wait_for_live_writer(tmp_path, capsys):
    source_root, target = tmp_path / "legacy", tmp_path / "target"
    _seed_legacy(source_root, _round("old", "reply", "old"))
    source = source_root / "checkpoint.db"
    source_bytes = source.read_bytes()
    args = ["--source", str(source), "--root", str(target)]
    for command, status in (("inspect", "inspected"), ("verify", "would_import")):
        assert migrate_cli([command, *args]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["sessions"][0]["status"] == status
        assert not target.exists()
    with pytest.raises(SystemExit) as error:
        migrate_cli(["apply", *args])
    assert error.value.code == 2
    capsys.readouterr()
    target.mkdir()
    with SessionFileLock(target / f"{SID}.lock", SID):
        assert migrate_cli(["apply", *args, "--service-stopped"]) == 1
        report = json.loads(capsys.readouterr().out)
        assert report["sessions"][0]["status"] == "conflict"
        assert "already opened by another writer" in report["sessions"][0]["reason"]
        assert not (target / f"{SID}.jsonl").exists()
    assert migrate_cli(["apply", *args, "--service-stopped"]) == 0
    assert json.loads(capsys.readouterr().out)["sessions"][0]["status"] == "imported"
    assert source.read_bytes() == source_bytes


async def test_migrated_snapshot_survives_runtime_rotation_and_archive_recovery(monkeypatch, tmp_path):
    from openjiuwen.core.session.checkpointer.migration import has_published_snapshot
    from openjiuwen.core.session.checkpointer.jsonl.path_security import resolve_session_files

    _seed_legacy(tmp_path, _round("old", "reply", "old"))
    now = time.time() - 60
    os.utime(tmp_path / "checkpoint.db", (now, now))
    monkeypatch.setenv("CHECKPOINT_JSONL_MAX_SEGMENT_EVENTS", "1")
    await _seed_jsonl(tmp_path, _round("new", "reply", "new"))
    cp = await _shared(tmp_path, monkeypatch)
    paths = resolve_session_files(tmp_path, SID)
    fingerprint = _statuses(tmp_path)[SID]["target"]
    try:
        session = await _restored(cp)
        assert _messages(session) == ["old", "reply", "new", "reply"]
        for value in (1, 2):
            session.update_state({"iteration": value})
            await cp.post_agent_execute(session._inner)
    finally:
        await cp.close()
    assert paths.list_archives()
    assert has_published_snapshot(paths, fingerprint)
    paths.active.unlink()
    cp = JsonlCheckpointer(JsonlCheckpointerOptions(root=tmp_path))
    try:
        assert _messages(await _restored(cp)) == ["old", "reply", "new", "reply"]
    finally:
        await cp.close()


async def test_yaml_unquoted_off_disables_migration(monkeypatch, tmp_path):
    _seed_legacy(tmp_path, _round("old", "answer", "old"))
    settings = tmp_path / "config.yaml"
    settings.write_text("checkpointer:\n  migration:\n    mode: off\n", encoding="utf-8")
    monkeypatch.setattr(checkpoint_db, "get_config", lambda: load_yaml_dict(settings))

    cp = await _shared(tmp_path, monkeypatch)
    try:
        assert not await cp.session_exists(SID)
        assert not (tmp_path / ".migration").exists()
    finally:
        await cp.close()


async def test_round_overlap_and_target_only_entities_are_preserved(monkeypatch, tmp_path):
    overlap = [
        UserMessage(content="make a poster"),
        AssistantMessage(tool_calls=[ToolCall(id="poster", type="function", name="save", arguments="{}")]),
        ToolMessage(content="saved", tool_call_id="poster"),
        AssistantMessage(content="the poster is done"),
    ]
    older = _round("choose colors", "blue", "old")
    newer = _round("choose a font", "serif", "new")
    _seed_legacy(tmp_path, older + overlap)
    await _seed_jsonl(tmp_path, overlap + newer)
    graph = GraphState("existing-graph", 4, {}, [], {}, {})
    writer = JsonlCheckpointer(JsonlCheckpointerOptions(root=tmp_path))
    try:
        await writer.graph_store().save(SID, "existing-graph", graph)
    finally:
        await writer.close()

    cp = await _shared(tmp_path, monkeypatch)
    try:
        assert _messages(await _restored(cp)) == [msg.content for msg in older + overlap + newer]
        assert await cp.graph_store().get(SID, "existing-graph") == graph
    finally:
        await cp.close()


async def test_restart_recognizes_published_snapshot_when_receipt_was_interrupted(monkeypatch, tmp_path):
    _seed_legacy(tmp_path, _round("old", "answer", "old"))
    write_receipt = checkpoint_migration._atomic_json

    def fail_completed_receipt(path, record):
        if record.get("status") == "completed":
            raise OSError("interrupted before writing completion receipt")
        write_receipt(path, record)

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint_migration, "_atomic_json", fail_completed_receipt)
        cp = await _shared(tmp_path, monkeypatch)
    try:
        session = await _restored(cp)
        session.update_state({"new_turn_state": True})
        await cp.post_agent_execute(session._inner)
    finally:
        await cp.close()
    active = tmp_path / f"{SID}.jsonl"
    before = active.read_bytes()
    assert before.count(b"\n") == 2

    checkpoint_db.reset_shared_checkpoint_for_tests()
    cp = await _shared(tmp_path, monkeypatch)
    try:
        assert _statuses(tmp_path)[SID]["status"] == "already_published"
        assert active.read_bytes() == before
        assert (await _restored(cp)).get_state("new_turn_state") is True
    finally:
        await cp.close()


@pytest.mark.parametrize("conflict", ["pending", "bad_crc", "rewritten", "misaligned", "missing_offload"])
async def test_conflict_keeps_existing_log_and_does_not_block_other_sessions(monkeypatch, tmp_path, conflict):
    old = _round("old", "response", "old")
    new = _round("new", "answer", "new")
    if conflict == "missing_offload":
        old[-1].content = "summary [[OFFLOAD: handle=gone, type=in_memory]]"
    with closing(sqlite3.connect(tmp_path / "checkpoint.db")) as conn:
        _sqlite_rows(conn, {SID: old, "valid": _round("other", "ok", "other")})
    db = tmp_path / "checkpoint.db"
    os.utime(db, (time.time() - 60, time.time() - 60))
    if conflict == "rewritten":
        await _seed_jsonl(tmp_path, old + new)
    if conflict == "misaligned":
        new[0].metadata["context_message_id"] = "old-q"
    await _seed_jsonl(tmp_path, new, step=conflict == "pending")
    active = tmp_path / f"{SID}.jsonl"
    if conflict == "bad_crc":
        with active.open("ab") as handle:
            handle.write(b"torn")
    before = active.read_bytes()
    cp = await _shared(tmp_path, monkeypatch)
    try:
        statuses = _statuses(tmp_path)
        assert statuses[SID]["status"] == "conflict"
        assert active.read_bytes() == before
        if conflict == "pending":
            session = await _restored(cp)
            assert cp.peek_agent_step_resume(session._inner) == StepResume(0, "pending")
        assert statuses["valid"]["status"] == "imported"
        assert _messages(await _restored(cp, "valid")) == ["other", "ok"]
    finally:
        await cp.close()


async def test_distinct_tenant_roots_keep_same_session_id_isolated(monkeypatch, tmp_path):
    adapters = []
    expected = []
    try:
        for label in ("tenant_a", "tenant_b"):
            root = tmp_path / label
            messages = _round(f"{label}-question", f"{label}-answer", label)
            _seed_legacy(root / ".checkpoint", messages)
            adapter = _tenant_adapter(root, service=label)
            await adapter.set_checkpoint()
            adapters.append(adapter)
            expected.append([m.content for m in messages])

        for adapter, contents in zip(adapters, expected):
            assert _messages(await _restored(adapter._checkpointer)) == contents
        tenant_root = tmp_path / "tenant_a"
        sessions_root = tenant_root / "agent" / "sessions"
        session_dir = sessions_root / SID
        session_dir.mkdir(parents=True)
        monkeypatch.setattr(session_handlers, "_sessions_dir_for_request", lambda _req: sessions_root)
        monkeypatch.setattr("jiuwenswarm.common.utils.get_multi_tenant_user_workspace_dir",
                            lambda *args, **kwargs: tenant_root)
        CheckpointerFactory.set_default_checkpointer(adapters[1]._checkpointer)
        ctx = SimpleNamespace(
            request=AgentRequest(
                request_id="delete-tenant-a", channel_id="officeclaw",
                agent_id="agent", service_id="tenant_a", req_method=ReqMethod.SESSION_DELETE,
                params={"session_id": SID},
            ),
            services=SimpleNamespace(agent_manager=None, ensure_persistent_checkpointer_response=AsyncMock()),
            sink=SimpleNamespace(send_wire=AsyncMock()),
        )
        ctx.services.ensure_persistent_checkpointer_response.return_value = None
        await session_handlers.handle_session_delete(ctx)
        assert not session_dir.exists()
        assert not await adapters[0]._checkpointer.session_exists(SID)
        assert await adapters[1]._checkpointer.session_exists(SID)
        assert CheckpointerFactory.get_checkpointer() is adapters[1]._checkpointer
        await adapters[0]._checkpointer.close()
        checkpoint_db.reset_shared_checkpoint_for_tests()
        adapters[0]._checkpointer = None
        await adapters[0].set_checkpoint()
        assert not await adapters[0]._checkpointer.session_exists(SID)
        assert _statuses(tenant_root / ".checkpoint")[SID]["status"] == "deleted"
    finally:
        for adapter in adapters:
            if adapter._checkpointer is not None:
                await adapter._checkpointer.close()


@pytest.mark.parametrize("temporary", [False, True])
async def test_history_fallback_survives_first_invoke_and_preserves_other_context(monkeypatch, tmp_path, temporary):
    cp = await _shared(tmp_path, monkeypatch)
    try:
        agent, model = _agent(monkeypatch)
        session = await _restored(cp)
        other = {"messages": [], "offload_messages": {"handle": [UserMessage(content="keep")]}}
        session.update_state({"context": {"other": other}, "extra": {"keep": True}})
        if temporary:
            await session.commit()
            # Compare against the persisted shape, including Core's optional context fields.
            other = (await _restored(cp)).get_state("context")["other"]
        deep = SimpleNamespace(react_agent=agent, card=CARD, _interaction_session=None if temporary else session)
        monkeypatch.setattr(session_ops_service, "history_exists", lambda _sid: True)
        monkeypatch.setattr(session_ops_service, "load_history_records", lambda _sid: [
            {"role": "user", "content": "old prompt", "request_id": "first"},
            {"role": "assistant", "content": "old reply", "event_type": "chat.final", "request_id": "first"},
        ])
        assert await session_ops_service.warmup_session_context(deep_agent=deep, session_id=SID)
        if temporary:
            session = await _restored(cp)
        assert session.get_state("context")["other"] == other
        assert session.get_state("extra") == {"keep": True}
        await agent.invoke({"query": "continue"}, session=session)
        payload = model.await_args.kwargs["messages"]
        assert [m.content for m in payload if m.role != "system"] == ["old prompt", "old reply", "continue"]
    finally:
        await cp.close()


async def test_temporary_warmup_keeps_explicit_empty_context_read_only(monkeypatch, tmp_path):
    await _seed_jsonl(tmp_path, [])
    cp = await _shared(tmp_path, monkeypatch)
    try:
        agent, _ = _agent(monkeypatch)
        deep = SimpleNamespace(react_agent=agent, card=CARD)
        monkeypatch.setattr(session_ops_service, "history_exists", lambda _sid: True)
        monkeypatch.setattr(session_ops_service, "load_history_records", lambda _sid: pytest.fail("unexpected history"))
        save = AsyncMock(wraps=cp.post_agent_execute)
        monkeypatch.setattr(cp, "post_agent_execute", save)
        assert await session_ops_service.warmup_session_context(deep_agent=deep, session_id=SID)
        save.assert_not_awaited()
        assert _messages(await _restored(cp)) == []
    finally:
        await cp.close()
