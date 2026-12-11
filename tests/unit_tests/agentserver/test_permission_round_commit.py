"""Accepted rounds cannot resume with stale identity after a disk failure."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.session import InteractiveInput
from openjiuwen.harness.schema.interaction import SendInputRequest

from jiuwenswarm.common.permission_invocation import PermissionProfileError, prepare_permission_invocation
from jiuwenswarm.common.schema.agent import AgentRequest


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_metadata
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", lambda: {"permissions": {"enabled": True}})
    session_metadata._METADATA_CACHE.clear()
    session_metadata.update_session_metadata(
        session_id="round-test", project_dir=str(workspace), permission_profile="default",
        permission_round={"request_id": "old", "profile": "default", "project_dir": str(workspace), "trusted_dirs": []},
        sync_write=True,
    )
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    accepted = []

    async def accept(dispatch):
        accepted.append(dispatch)

    adapter._instance = SimpleNamespace(send_input=accept)
    yield SimpleNamespace(
        adapter=adapter, accepted=accepted, sessions=sessions,
        journal=sessions / "round-test" / "permission-round.json",
        metadata=sessions / "round-test" / "metadata.json", storage=session_metadata,
    )
    session_metadata._METADATA_CACHE.clear()


def request(rid="new", profile="full_access", **params):
    return AgentRequest(request_id=rid, session_id="round-test", channel_id="desktop", params={
        "query": "check", **({"permission_profile": profile} if profile else {}), **params,
    })


async def send(runtime, req=None):
    req = req or request()
    await runtime.adapter._send_input_with_permissions(req, SendInputRequest(request_id=req.request_id, inputs={"query": "check"}))


@pytest.mark.asyncio
async def test_approval_reply_receipt_points_to_original_reader_when_resuming(runtime):
    from jiuwenswarm.server.runtime import runtime_guard_stream as streams

    resume = AsyncMock(return_value=None)
    runtime.adapter._instance = SimpleNamespace(send_interrupt_input=resume)

    transport = object()
    origin = streams.begin(transport, request("old"))
    origin.rail_cards.add("call")
    reply = request("reply", None, source="permission_interrupt", request_id="call", answers=[])
    receipt = streams.begin(transport, reply)
    try:
        answer = InteractiveInput()
        answer.update("call", {"approved": True})
        output = await runtime.adapter._send_input_with_permissions(
            reply, SendInputRequest(request_id=reply.request_id, inputs={"query": answer}), resume_with_output=True,
        )

        assert output is None
        assert receipt.receipt_for == origin.request_id
        resume.assert_awaited_once()
        assert resume.await_args.args[0].request_id == reply.request_id
        assert resume.await_args.args[0].inputs["query"].user_inputs == answer.user_inputs
    finally:
        streams.close(receipt)
        streams.close(origin)


@pytest.mark.asyncio
@pytest.mark.parametrize("already_cancelled", [True, False])
async def test_cancelled_approval_rejects_input_or_releases_new_output_stream(runtime, already_cancelled):
    from jiuwenswarm.server.request_context import reset_current_stream_stop, set_current_stream_stop

    stopped = asyncio.Event()
    if already_cancelled:
        stopped.set()
    stream = SimpleNamespace(close=AsyncMock())

    async def accept(_dispatch):
        stopped.set()
        return stream

    resume = AsyncMock(side_effect=accept)
    runtime.adapter._instance = SimpleNamespace(send_interrupt_input=resume)
    reply = request("reply", None, source="permission_interrupt", request_id="call", answers=[])
    answer = InteractiveInput()
    answer.update("call", {"approved": True})
    token = set_current_stream_stop(stopped)
    try:
        with pytest.raises(asyncio.CancelledError):
            await runtime.adapter._send_input_with_permissions(
                reply, SendInputRequest(request_id=reply.request_id, inputs={"query": answer}), resume_with_output=True,
            )
    finally:
        reset_current_stream_stop(token)
    if already_cancelled:
        resume.assert_not_awaited()
        stream.close.assert_not_awaited()
    else:
        resume.assert_awaited_once()
        stream.close.assert_awaited_once_with(abort_active_round=True)


@pytest.mark.asyncio
async def test_pending_write_failure_does_not_send_input_or_change_default(runtime, monkeypatch):
    from jiuwenswarm.common import config
    replace = config._atomic_replace

    def fail_journal(source, destination):
        if Path(destination).name == "permission-round.json":
            raise OSError("pending write failed")
        return replace(source, destination)

    monkeypatch.setattr(config, "_atomic_replace", fail_journal)
    before = runtime.metadata.read_bytes()
    with pytest.raises(OSError, match="pending write failed"):
        await send(runtime)
    assert runtime.accepted == [] and runtime.metadata.read_bytes() == before


@pytest.mark.asyncio
async def test_accept_then_metadata_failure_blocks_resume_even_after_cache_clear(runtime, monkeypatch):
    monkeypatch.setattr(runtime.storage, "_write_metadata_sync", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("metadata failed")))
    with pytest.raises(OSError, match="metadata failed"):
        await send(runtime)
    assert len(runtime.accepted) == 1
    runtime.storage._METADATA_CACHE.clear()
    with pytest.raises(PermissionProfileError, match="ROUND_COMMIT_PENDING"):
        prepare_permission_invocation(request(profile=None), is_new_round=False)
    assert json.loads(runtime.journal.read_text(encoding="utf-8"))["status"] == "pending"


@pytest.mark.asyncio
async def test_final_journal_commit_failure_does_not_allow_resume(runtime, monkeypatch):
    from jiuwenswarm.common import config
    replace = config._atomic_replace

    def fail_commit(source, destination):
        if Path(destination).name == "permission-round.json" and json.loads(Path(source).read_text(encoding="utf-8"))["status"] == "committed":
            raise OSError("commit failed")
        return replace(source, destination)

    monkeypatch.setattr(config, "_atomic_replace", fail_commit)
    with pytest.raises(OSError, match="commit failed"):
        await send(runtime)
    assert len(runtime.accepted) == 1
    with pytest.raises(PermissionProfileError, match="ROUND_COMMIT_PENDING"):
        prepare_permission_invocation(request(profile=None), is_new_round=False)


@pytest.mark.asyncio
async def test_core_rejection_restores_previous_committed_round_without_saving_new_default(runtime):
    await send(runtime, request("first", "auto_approve"))
    assert runtime.journal.is_file()
    previous_journal, previous_metadata = runtime.journal.read_bytes(), runtime.metadata.read_bytes()

    async def reject(dispatch):
        raise RuntimeError("busy")

    runtime.adapter._instance.send_input = reject
    with pytest.raises(RuntimeError, match="busy"):
        await send(runtime, request("rejected"))
    assert runtime.journal.read_bytes() == previous_journal
    assert runtime.metadata.read_bytes() == previous_metadata
    restored = prepare_permission_invocation(request(profile=None), is_new_round=False)
    assert restored.profile == "auto_approve"


@pytest.mark.parametrize("contents", [
    "broken", '{"schema_version":1,"status":"pending","request_id":"new"}',
    '{"schema_version":1,"status":[],"request_id":"new","round":{}}',
])
def test_restart_with_unfinished_or_corrupt_journal_never_uses_old_round(runtime, contents):
    runtime.journal.write_text(contents, encoding="utf-8")
    runtime.storage._METADATA_CACHE.clear()
    with pytest.raises(PermissionProfileError, match="ROUND_COMMIT_PENDING"):
        prepare_permission_invocation(request(profile=None), is_new_round=False)


def test_failed_synchronous_metadata_replace_preserves_disk_and_cached_default(runtime, monkeypatch):
    from jiuwenswarm.common import config
    replace = config._atomic_replace
    before = runtime.metadata.read_bytes()

    def fail_metadata(source, destination):
        if Path(destination) == runtime.metadata:
            raise OSError("atomic metadata failed")
        return replace(source, destination)

    monkeypatch.setattr(config, "_atomic_replace", fail_metadata)
    with pytest.raises(OSError, match="atomic metadata failed"):
        runtime.storage.update_session_metadata(session_id="round-test", permission_profile="full_access", sync_write=True)
    assert runtime.metadata.read_bytes() == before
    assert runtime.storage.get_session_metadata("round-test", enable_writeback=False)["permission_profile"] == "default"


@pytest.mark.asyncio
async def test_committed_round_survives_cache_clear_and_remains_read_only(runtime):
    await send(runtime)
    runtime.storage._METADATA_CACHE.clear()
    before = {p.name: p.read_bytes() for p in runtime.metadata.parent.iterdir()}
    resumed = prepare_permission_invocation(request(profile=None), is_new_round=False)
    assert resumed.profile == "full_access"
    assert {p.name: p.read_bytes() for p in runtime.metadata.parent.iterdir()} == before
    assert json.loads(runtime.journal.read_text(encoding="utf-8"))["status"] == "committed"


@pytest.mark.asyncio
async def test_late_stale_metadata_write_cannot_restore_previous_permission_identity(runtime):
    stale = runtime.metadata.read_bytes()
    await send(runtime)
    runtime.metadata.write_bytes(stale)  # An older asynchronous writer completes last.
    runtime.storage._METADATA_CACHE.clear()
    assert prepare_permission_invocation(request(profile=None), is_new_round=False).profile == "full_access"
    assert prepare_permission_invocation(request(profile=None), is_new_round=True).profile == "full_access"


@pytest.mark.asyncio
async def test_legacy_server_runtime_trust_is_frozen_at_admission_when_params_omit_it(runtime):
    trusted = str(runtime.sessions.parent / "server-trusted")
    state = [trusted]
    runtime.adapter._permission_rail = SimpleNamespace(_jiuwenswarm_runtime_trusted_dirs_state=state)
    await send(runtime)
    state[:] = [str(runtime.sessions.parent / "replacement")]
    resumed = prepare_permission_invocation(request(profile=None), is_new_round=False)
    assert resumed.trusted_dirs == (trusted,)


@pytest.mark.asyncio
async def test_cancellation_during_admission_leaves_recovery_blocked(runtime):
    import asyncio

    async def interrupted(dispatch):
        raise asyncio.CancelledError()

    runtime.adapter._instance.send_input = interrupted
    with pytest.raises(asyncio.CancelledError):
        await send(runtime)
    assert json.loads(runtime.journal.read_text(encoding="utf-8"))["status"] == "pending"
    with pytest.raises(PermissionProfileError, match="ROUND_COMMIT_PENDING"):
        prepare_permission_invocation(request(profile=None), is_new_round=False)


@pytest.mark.asyncio
async def test_failed_rejection_rollback_leaves_pending_instead_of_old_resumable_identity(runtime, monkeypatch):
    from jiuwenswarm.common import config
    await send(runtime, request("first", "auto_approve"))
    replace = config._atomic_replace

    async def reject(dispatch):
        raise RuntimeError("busy")

    def fail_restore(source, destination):
        if Path(destination).name == "permission-round.json" and json.loads(Path(source).read_text(encoding="utf-8"))["status"] == "committed":
            raise OSError("restore failed")
        return replace(source, destination)

    runtime.adapter._instance.send_input = reject
    monkeypatch.setattr(config, "_atomic_replace", fail_restore)
    with pytest.raises(OSError, match="restore failed"):
        await send(runtime, request("rejected"))
    with pytest.raises(PermissionProfileError, match="ROUND_COMMIT_PENDING"):
        prepare_permission_invocation(request(profile=None), is_new_round=False)


@pytest.mark.parametrize("sid", ["../escape", "..\\escape", "C:escape", ".", ".."])
def test_round_store_cannot_read_or_create_outside_session_directory(runtime, sid):
    req = request()
    req.session_id = sid
    with pytest.raises(PermissionProfileError, match="INVALID_SESSION_ID"):
        prepare_permission_invocation(req, is_new_round=False)
