# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Front-observed Worker failures survive reconnect and fresh history queries."""

import asyncio
import importlib
import json
import threading
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from e2a.wire_codec import parse_agent_server_wire_unary

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod, SESSION_REQUEST_COMPLETED_EVENT
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.ipc.protocol import KIND_REQUEST_DONE
from jiuwenswarm.server.runtime.session import session_history as history
from jiuwenswarm.server.runtime.session import session_metadata as metadata
from jiuwenswarm.server.runtime.session.session_info import to_session_info
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor
from jiuwenswarm.common import paths


@pytest.fixture
def sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(history, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setattr(metadata, "get_agent_sessions_dir", lambda: root)
    for name in ("_METADATA_CACHE", "_METADATA_CACHE_GENERATIONS", "_CACHE_DISK_STAMPS", "_PENDING_FIELDS"):
        monkeypatch.setattr(metadata, name, {})
    path = root / "failed-session"
    path.mkdir()
    (path / "metadata.json").write_text(json.dumps({
        "session_id": "failed-session", "title": "Keep my conversation", "channel_id": "web",
        "last_user_message_at": 100.0, "message_count": 1,
    }), encoding="utf-8")
    (path / "history.jsonl").write_text(json.dumps({
        "id": "turn:user", "request_id": "turn", "role": "user", "content": "Continue working", "timestamp": 100.0,
    }) + "\n", encoding="utf-8")
    yield root
    assert metadata.flush_pending_writes(10)
    assert history.flush_pending_writes(10)


class Gateway:
    def __init__(self, *, disconnected=False):
        self.frames = []
        self.disconnected = disconnected

    async def send(self, raw):
        if self.disconnected:
            raise ConnectionError("browser disconnected")
        self.frames.append(json.loads(raw))


def request(**overrides):
    return AgentRequest(**{
        "request_id": "turn", "session_id": "failed-session", "channel_id": "web",
        "req_method": ReqMethod.CHAT_SEND, "is_stream": True, "params": {"content": "Continue working"},
        **overrides,
    })


def records(root):
    return [json.loads(line) for line in (root / "failed-session/history.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnected", [False, True])
@pytest.mark.parametrize("request_id", ["turn", " turn "])
async def test_worker_failure_survives_new_supervisor_and_history_query(sessions, disconnected, request_id):
    gateway = Gateway(disconnected=disconnected)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    await supervisor._emit_error(
        gateway, request(request_id=request_id), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED",
    )
    # Repeated delivery, including from a fresh Front, has one durable identity.
    fresh = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    await fresh._emit_error(
        gateway, request(request_id=request_id), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED",
    )
    failures = [row for row in records(sessions) if row.get("event_type") == "chat.error"]
    assert len(failures) == 1
    assert failures[0]["content"] == "runtime worker closed"
    assert failures[0]["code"] == "WORKER_CLOSED"
    assert failures[0]["id"] == "turn:worker-error"
    from jiuwenswarm.server.control.history_service import load_history_cursor_page
    page = load_history_cursor_page("failed-session", None)
    assert any(row.get("id") == "turn:worker-error" for row in page["messages"])
    info = to_session_info(metadata.get_session_metadata("failed-session", cache_bust=True))
    assert info["last_turn_error"]["request_id"] == "turn"
    assert info["title"] == "Keep my conversation"
    assert info["message_count"] == 1
    if not disconnected:
        assert parse_agent_server_wire_unary(gateway.frames[-1]).payload["message_id"] == failures[0]["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides,code", [
    ({"params": {"attach_only": True}}, "WORKER_CLOSED"),
    ({"req_method": ReqMethod.CHAT_CANCEL}, "WORKER_CLOSED"),
    ({}, "RUNTIME_WARMING"),
    ({}, "RUNTIME_DRAINING"),
    ({"session_id": "never-created"}, "WORKER_CLOSED"),
    ({"request_id": "   "}, "WORKER_CLOSED"),
])
async def test_nonbusiness_or_missing_session_errors_do_not_create_failure_history(sessions, overrides, code):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    await supervisor._emit_error(Gateway(), request(**overrides), asyncio.Lock(), "worker unavailable", code=code)
    assert len(records(sessions)) == 1
    assert not (sessions / "never-created").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["_closing", "_stopping", "_terminating"])
async def test_intentional_front_shutdown_does_not_persist_a_worker_crash(sessions, flag):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    setattr(supervisor, flag, True)
    await supervisor._emit_error(Gateway(), request(), asyncio.Lock(), "runtime worker stopped", code="WORKER_CLOSED")
    assert len(records(sessions)) == 1


@pytest.mark.asyncio
async def test_persistence_failure_still_delivers_live_error(sessions, monkeypatch):
    def fail(**kwargs):
        raise OSError("disk unavailable")
    monkeypatch.setattr(history, "persist_worker_failure", fail)
    gateway = Gateway()
    await RuntimeSupervisor(Readiness(), forwarder=EventForwarder())._emit_error(
        gateway, request(), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED")
    assert parse_agent_server_wire_unary(gateway.frames[-1]).payload["code"] == "WORKER_CLOSED"


@pytest.mark.asyncio
async def test_persistence_runs_off_loop_under_request_tenant(sessions, monkeypatch):
    from jiuwenswarm.enterprise.tenant import tenant_identity

    event_loop_thread = threading.get_ident()
    active = threading.local()
    original = history.persist_worker_failure

    @contextmanager
    def bind(req):
        active.user = req.user_id
        yield

    def persist(**kwargs):
        assert threading.get_ident() != event_loop_thread
        assert active.user == "tenant-owner"
        return original(**kwargs)

    monkeypatch.setattr(tenant_identity, "bind_control_tenant", bind)
    monkeypatch.setattr(history, "persist_worker_failure", persist)
    await RuntimeSupervisor(Readiness())._emit_error(
        Gateway(), request(user_id="tenant-owner"), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED")
    assert len(records(sessions)) == 2


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("prior", ["success", "error", "mid-final"])
def test_completed_requests_and_primary_errors_are_not_reported_again(sessions, monkeypatch, legacy, prior):
    path = sessions / "failed-session/history.jsonl"
    rows = records(sessions)
    if prior == "success":
        rows.append({"role": "assistant", "request_id": "turn", "event_type": SESSION_REQUEST_COMPLETED_EVENT,
                     "status": "success", "content": ""})
    elif prior == "error":
        rows.append({"role": "assistant", "request_id": "turn", "event_type": "chat.error", "content": "primary error"})
    else:
        rows.append({"role": "assistant", "request_id": "turn", "event_type": "chat.final", "content": "Partial segment"})
    if legacy:
        path.unlink()
        path = path.with_suffix(".json")
        path.write_text(json.dumps(rows), encoding="utf-8")
    else:
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", "1" if legacy else "0")
    result = history.persist_worker_failure(session_id="failed-session", request_id="turn", channel_id="web",
                                           error="runtime worker closed", code="WORKER_CLOSED", timestamp=101.0)
    assert (result is not None) == (prior == "mid-final")
    assert len(history.load_history_records("failed-session")) == len(rows) + (prior == "mid-final")


def test_old_failure_cannot_replace_newer_error_summary(sessions):
    metadata.record_session_turn_error("failed-session", {"error": "new", "timestamp": 105.0})
    metadata.record_session_turn_error("failed-session", {"error": "old", "timestamp": 101.0})
    assert metadata.get_session_metadata("failed-session", cache_bust=True)["last_turn_error"]["error"] == "new"


def test_archived_session_is_not_recreated_by_late_failure(sessions):
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    lifecycle_path = lc.resource_path("session", "failed-session")
    lifecycle_path.parent.mkdir(parents=True, exist_ok=True)
    lifecycle_path.write_text(json.dumps({"write_blocked": True, "generation": 1}), encoding="utf-8")
    with pytest.raises(lc.LifecycleError):
        history.persist_worker_failure(session_id="failed-session", request_id="turn", channel_id="web",
                                       error="runtime worker closed", code="WORKER_CLOSED", timestamp=101.0)
    assert len(records(sessions)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("origin", "expected"), [
    ("legacy", "REQUEST_FAILED"), ("worker-refusal", "RUNTIME_FAILED"),
    ("supervisor", "WORKER_CLOSED"), ("supervisor", "RUNTIME_FAILED"),
    ("supervisor", "WORKER_UNSTABLE"), ("supervisor", "WORKER_UNRESPONSIVE"),
    ("supervisor", "IPC_DISCONNECTED"), ("supervisor", "STREAM_RECOVERY_FAILED"),
])
async def test_only_front_observed_worker_failures_change_history(sessions, monkeypatch, origin, expected):
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())

    async def send(frame):
        if origin != "supervisor":
            supervisor._finish_request({
                "kind": KIND_REQUEST_DONE, "dispatch_id": frame["dispatch_id"], "ok": False,
                "error": "another live AgentServer owns the session runtime",
                **({"code": expected} if origin == "worker-refusal" else {}),
            })
        else:
            await supervisor._fail_pending("interrupted", code=expected)

    conn = SimpleNamespace(send=send)
    monkeypatch.setattr(supervisor, "_published_ipc", lambda worker_id: conn)
    gateway = Gateway()
    await supervisor.dispatch_parsed_request(gateway, request(), asyncio.Lock())
    response = parse_agent_server_wire_unary(gateway.frames[-1])
    assert response.ok is False and response.payload["code"] == expected
    saved = metadata.get_session_metadata("failed-session", cache_bust=True)
    if origin != "supervisor":
        assert len(records(sessions)) == 1
        assert "last_turn_error" not in saved
    else:
        assert records(sessions)[-1]["id"] == "turn:worker-error"
        assert records(sessions)[-1]["code"] == saved["last_turn_error"]["code"] == expected
        assert saved["last_turn_error"]["request_id"] == "turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("method,stream", [
    (ReqMethod.HISTORY_GET, False), (ReqMethod.HISTORY_GET, True),
    (ReqMethod.SESSION_LIST, False), (ReqMethod.SESSION_GET_METADATA, False),
])
async def test_live_error_is_prompt_and_immediate_refresh_waits_for_commit(sessions, monkeypatch, method, stream):
    from jiuwenswarm.server.front.admission import ExecutionAdmission
    from jiuwenswarm.server.front.router import MethodRouter

    entered, release = threading.Event(), threading.Event()
    delivered = asyncio.Event()
    original = history.persist_worker_failure

    def blocked(**kwargs):
        entered.set()
        assert release.wait(3), "test did not release persistence"
        return original(**kwargs)

    class LiveGateway(Gateway):
        async def send(self, raw):
            await super().send(raw)
            delivered.set()

    monkeypatch.setattr(history, "persist_worker_failure", blocked)
    readiness = Readiness()
    supervisor = RuntimeSupervisor(readiness, forwarder=EventForwarder())
    admission = ExecutionAdmission(readiness)
    admission.attach_backend(supervisor)
    router = MethodRouter(readiness, admission)
    live = LiveGateway()
    emit = asyncio.create_task(supervisor._emit_error(
        live, request(), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED",
    ))
    query_gateway = Gateway()
    query = None
    try:
        await asyncio.wait_for(delivered.wait(), 1)
        assert await asyncio.to_thread(entered.wait, 1)
        assert not emit.done()
        query = asyncio.create_task(router.dispatch(query_gateway, request(
            request_id="refresh", req_method=method, is_stream=stream,
            params={"session_id": "failed-session", "cursor": None},
        ), asyncio.Lock()))
        await asyncio.sleep(0.05)
        assert not query.done()
        assert query_gateway.frames == []
    finally:
        release.set()
        await emit
        if query is not None:
            await query
    wire = json.dumps(query_gateway.frames)
    if method == ReqMethod.HISTORY_GET:
        assert "turn:worker-error" in wire
    else:
        assert "last_turn_error" in wire
    assert not supervisor._failure_history


@pytest.mark.asyncio
async def test_failure_read_wait_is_scoped_and_query_cancellation_does_not_cancel_write(sessions, monkeypatch):
    from jiuwenswarm.enterprise.tenant import tenant_identity

    entered, release = threading.Event(), threading.Event()
    original = history.persist_worker_failure

    def blocked(**kwargs):
        entered.set()
        assert release.wait(3), "test did not release persistence"
        return original(**kwargs)

    monkeypatch.setattr(history, "persist_worker_failure", blocked)
    monkeypatch.setattr(tenant_identity, "extract_tenant_key", lambda req: req.user_id or "default")
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    emit = asyncio.create_task(supervisor._emit_error(
        Gateway(), request(), asyncio.Lock(), "worker closed", code="WORKER_CLOSED",
    ))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        for overrides in [
            {"req_method": ReqMethod.HEALTH_CHECK_GET_CONF},
            {"req_method": ReqMethod.HISTORY_GET, "session_id": "other-session", "params": {}},
            {"req_method": ReqMethod.SESSION_LIST, "user_id": "other-tenant"},
        ]:
            await asyncio.wait_for(supervisor.wait_for_failure_history(request(**overrides)), 0.5)
        query = asyncio.create_task(supervisor.wait_for_failure_history(request(req_method=ReqMethod.HISTORY_GET)))
        await asyncio.sleep(0)
        query.cancel()
        with pytest.raises(asyncio.CancelledError):
            await query
        assert not emit.done()
    finally:
        release.set()
        await emit
    assert records(sessions)[-1]["id"] == "turn:worker-error"
    assert not supervisor._failure_history


def test_slow_failure_write_does_not_lock_other_sessions(sessions, monkeypatch):
    import shutil

    shutil.copytree(sessions / "failed-session", sessions / "other-session")
    entered, release = threading.Event(), threading.Event()
    original = history._append_record_unfenced

    def blocked(path, record):
        if path.parent.name == "failed-session":
            entered.set()
            assert release.wait(3), "test did not release persistence"
        original(path, record)

    monkeypatch.setattr(history, "_append_record_unfenced", blocked)

    def persist(session_id):
        return history.persist_worker_failure(
            session_id=session_id, request_id="turn", channel_id="web",
            error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(persist, "failed-session")
        try:
            assert entered.wait(1)
            other = pool.submit(persist, "other-session")
            assert other.result(timeout=1)["id"] == "turn:worker-error"
            assert not slow.done()
        finally:
            release.set()
        assert slow.result(timeout=2)["id"] == "turn:worker-error"


def test_partial_failure_append_is_rolled_back_and_retry_keeps_history(sessions, monkeypatch):
    path = sessions / "failed-session/history.jsonl"
    before = path.read_bytes()
    original = history._append_record_unfenced

    def partial_write(path, record):
        with path.open("ab") as stream:
            stream.write(b'{"partial":')
        raise OSError("disk full during write")

    monkeypatch.setattr(history, "_append_record_unfenced", partial_write)
    with pytest.raises(OSError, match="disk full"):
        history.persist_worker_failure(
            session_id="failed-session", request_id="turn", channel_id="web",
            error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
        )
    assert path.read_bytes() == before
    assert "last_turn_error" not in metadata.get_session_metadata("failed-session", cache_bust=True)
    monkeypatch.setattr(history, "_append_record_unfenced", original)
    result = history.persist_worker_failure(
        session_id="failed-session", request_id="turn", channel_id="web",
        error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
    )
    assert records(sessions)[-1] == result
    assert len(records(sessions)) == 2


def test_stale_worker_snapshot_cannot_erase_or_resurrect_front_failure_summary(sessions):
    stale = metadata.get_session_metadata("failed-session", cache_bust=True).copy()
    failure = {"request_id": "turn", "error": "worker closed", "code": "WORKER_CLOSED", "timestamp": 101.0}
    metadata.record_session_turn_error("failed-session", failure)
    stale["message_count"] = 2
    metadata._write_metadata_sync("failed-session", stale)
    saved = metadata.get_session_metadata("failed-session", cache_bust=True)
    assert saved["last_turn_error"] == failure
    assert saved["message_count"] == 2
    # A later explicit clear must also survive an older Worker snapshot.
    metadata.patch_session_metadata("failed-session", {"last_turn_error": None})
    metadata._write_metadata_sync("failed-session", saved)
    assert metadata.get_session_metadata("failed-session", cache_bust=True)["last_turn_error"] is None


def test_failure_projection_keeps_lock_order_when_project_binding_changes(sessions, monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    path = sessions / "failed-session/metadata.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value["project_id"] = "old-project"
    path.write_text(json.dumps(value), encoding="utf-8")
    original_read, original_lock = lc.raw_metadata, lc.resource_lock
    reads = 0
    held = []

    def rebind_after_initial_read(session_id):
        nonlocal reads
        value = original_read(session_id)
        reads += 1
        if reads == 1:
            path.write_text(json.dumps({**value, "project_id": "new-project"}), encoding="utf-8")
        return value

    @contextmanager
    def ordered_lock(kind, resource_id, **kwargs):
        if kind == "project" and (kind, resource_id) not in held:
            assert not any(key[0] == "session" for key in held), "project lock acquired while session is held"
        with original_lock(kind, resource_id, **kwargs):
            held.append((kind, resource_id))
            try:
                yield
            finally:
                held.pop()

    monkeypatch.setattr(lc, "raw_metadata", rebind_after_initial_read)
    monkeypatch.setattr(lc, "resource_lock", ordered_lock)
    metadata.record_session_turn_error("failed-session", {"error": "worker closed", "timestamp": 101.0})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["project_id"] == "new-project"
    assert saved["last_turn_error"]["error"] == "worker closed"


@pytest.fixture
def full_workspace_quota(monkeypatch):
    from jiuwenswarm.enterprise.capabilities.workspace import quota

    def deny_write(*, additional_bytes):
        assert additional_bytes >= 64
        raise quota.WorkspaceQuotaExceeded()

    monkeypatch.setattr(quota, "is_workspace_quota_enabled", lambda: True)
    monkeypatch.setattr(quota, "check_workspace_write", deny_write)
    return quota.WorkspaceQuotaExceeded


@pytest.mark.parametrize("legacy", [False, True])
def test_full_quota_rejects_failure_history_without_changing_files(
    sessions, monkeypatch, full_workspace_quota, legacy,
):
    path = sessions / "failed-session/history.jsonl"
    if legacy:
        rows = records(sessions)
        path.unlink()
        path = path.with_suffix(".json")
        path.write_text(json.dumps(rows), encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", "1" if legacy else "0")
    before = path.read_bytes()
    with pytest.raises(full_workspace_quota):
        history.persist_worker_failure(
            session_id="failed-session", request_id="turn", channel_id="web",
            error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
        )
    assert path.read_bytes() == before
    assert "last_turn_error" not in metadata.get_session_metadata("failed-session", cache_bust=True)


@pytest.mark.asyncio
async def test_full_quota_still_delivers_live_worker_failure(sessions, full_workspace_quota):
    gateway = Gateway()
    await RuntimeSupervisor(Readiness(), forwarder=EventForwarder())._emit_error(
        gateway, request(), asyncio.Lock(), "worker closed", code="WORKER_CLOSED",
    )
    assert parse_agent_server_wire_unary(gateway.frames[-1]).payload["code"] == "WORKER_CLOSED"
    assert len(records(sessions)) == 1


def test_legacy_failure_scan_has_bounded_memory(sessions, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", "1")
    path = sessions / "failed-session/history.jsonl"
    path.unlink()
    path = path.with_suffix(".json")
    with path.open("wb") as stream:
        stream.write(b'[{"role":"tool","event_type":"chat.tool_result","request_id":"old","content":"')
        for _ in range(256):
            stream.write(b"x" * 65536)
        stream.write(b'"}]')
    # Measure scanning and writing, excluding one-time parser imports.
    importlib.import_module("jiuwenswarm.server.runtime.session.history_stream")
    metadata.get_session_metadata("failed-session", cache_bust=True)
    tracemalloc.start()
    try:
        result = history.persist_worker_failure(
            session_id="failed-session", request_id="turn", channel_id="web",
            error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
        )
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["id"] == "turn:worker-error"
    assert peak < 8 * 1024 * 1024, f"failure scan retained {peak} bytes for a 16 MiB legacy row"


@pytest.mark.parametrize("legacy", [False, True])
def test_new_session_without_history_accepts_failure(sessions, monkeypatch, legacy):
    (sessions / "failed-session/history.jsonl").unlink()
    monkeypatch.setenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", "1" if legacy else "0")
    result = history.persist_worker_failure(
        session_id="failed-session", request_id="turn", channel_id="web",
        error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
    )
    assert result["id"] == "turn:worker-error"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("completed", [False, True])
def test_worker_failure_uses_canonical_history_request_identity(sessions, monkeypatch, legacy, completed):
    rows = records(sessions)
    if completed:
        rows.append({
            "request_id": "turn", "role": "assistant", "content": "",
            "event_type": SESSION_REQUEST_COMPLETED_EVENT, "status": "success",
        })
    path = sessions / "failed-session/history.jsonl"
    if legacy:
        path.unlink()
        path.with_suffix(".json").write_text(json.dumps(rows), encoding="utf-8")
    else:
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", "1" if legacy else "0")
    for _ in range(2):
        result = history.persist_worker_failure(
            session_id="failed-session", request_id=" turn ", channel_id="web",
            error="worker closed", code="WORKER_CLOSED", timestamp=101.0,
        )
        assert (result is None) == completed
    assert len(history.load_history_records("failed-session")) == 2


@pytest.fixture(params=[False, True], ids=["jsonl", "legacy-json"])
def failure_storage(sessions, monkeypatch, request):
    legacy = request.param
    monkeypatch.setenv("JIUWENSWARM_USE_LEGACY_HISTORY_JSON", "1" if legacy else "0")
    if legacy:
        path = sessions / "failed-session/history.jsonl"
        rows = records(sessions)
        path.unlink()
        path.with_suffix(".json").write_text(json.dumps(rows), encoding="utf-8")
    return sessions


def _persist_turn_failure(request_id="turn", timestamp=101.0, *, history_revision=0):
    return history.persist_worker_failure(
        session_id="failed-session", request_id=request_id, channel_id="web",
        error="runtime worker closed", code="WORKER_CLOSED", timestamp=timestamp,
        history_revision=history_revision,
    )


def _rewind_failed_session(sessions, monkeypatch, turn_index=1):
    from jiuwenswarm.agents.harness.common import session_ops_service as ops

    monkeypatch.setattr(ops, "get_agent_sessions_dir", lambda: sessions)
    result = ops.rewind_session(session_id="failed-session", turn_index=turn_index)
    assert metadata.flush_pending_writes(10)
    return result


def _append_second_user():
    history.append_history_record(
        session_id="failed-session", request_id="second", channel_id="web",
        role="user", content="Second turn", timestamp=200.0,
    )
    assert history.flush_pending_writes(10)


def test_rewind_removes_failure_projection_with_its_turn(failure_storage, monkeypatch):
    assert _persist_turn_failure() is not None
    result = _rewind_failed_session(failure_storage, monkeypatch)
    assert result["remaining_records"] == 0
    assert history.load_history_records("failed-session") == []
    info = to_session_info(metadata.get_session_metadata("failed-session", cache_bust=True))
    assert not info.get("last_turn_error")
    assert info["last_user_message_at"] == 0
    assert info["message_count"] == 0


def test_rewind_restores_retained_earlier_failure(failure_storage, monkeypatch):
    assert _persist_turn_failure() is not None
    _append_second_user()
    assert _persist_turn_failure("second", 201.0) is not None
    _rewind_failed_session(failure_storage, monkeypatch, turn_index=2)
    info = to_session_info(metadata.get_session_metadata("failed-session", cache_bust=True))
    assert info["last_turn_error"]["request_id"] == "turn"
    assert info["last_turn_error"]["timestamp"] == 101.0
    assert info["last_user_message_at"] == 100.0
    assert len(history.load_history_records("failed-session")) == 2


@pytest.mark.parametrize("direction,expected", [("from", "turn"), ("up_to", "second")])
def test_partial_compact_projects_only_retained_failures(failure_storage, monkeypatch, direction, expected):
    from jiuwenswarm.agents.harness.common import session_ops_service as ops

    monkeypatch.setattr(ops, "get_agent_sessions_dir", lambda: failure_storage)
    assert _persist_turn_failure() is not None
    _append_second_user()
    assert _persist_turn_failure("second", 201.0) is not None
    ops.compact_partial_session(session_id="failed-session", turn_index=2, direction=direction)
    assert metadata.flush_pending_writes(10)
    info = to_session_info(metadata.get_session_metadata("failed-session", cache_bust=True))
    assert info["last_turn_error"]["request_id"] == expected
    assert {row["request_id"] for row in history.load_history_records("failed-session")
            if row.get("supervisor_failure_record")} == {expected}


def test_rewind_rejects_old_writer_but_accepts_new_failure_without_user_history(failure_storage, monkeypatch):
    old_revision = history.get_history_revision("failed-session")
    _rewind_failed_session(failure_storage, monkeypatch)
    assert _persist_turn_failure(history_revision=old_revision) is None
    assert history.load_history_records("failed-session") == []
    current_revision = history.get_history_revision("failed-session")
    assert current_revision != old_revision
    assert _persist_turn_failure("new", 201.0, history_revision=current_revision) is not None
    assert [row["request_id"] for row in history.load_history_records("failed-session")] == ["new"]


def test_partial_compact_does_not_discard_pending_failure_of_retained_request(failure_storage, monkeypatch):
    from jiuwenswarm.agents.harness.common import session_ops_service as ops

    monkeypatch.setattr(ops, "get_agent_sessions_dir", lambda: failure_storage)
    old_revision = history.get_history_revision("failed-session")
    _append_second_user()
    ops.compact_partial_session(session_id="failed-session", turn_index=2, direction="up_to")
    assert _persist_turn_failure("turn", history_revision=old_revision) is None
    assert _persist_turn_failure("second", 201.0, history_revision=old_revision) is not None
    info = to_session_info(metadata.get_session_metadata("failed-session", cache_bust=True))
    assert info["last_turn_error"]["request_id"] == "second"


@pytest.mark.asyncio
async def test_live_error_then_rewind_before_failure_commit(failure_storage, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = history.persist_worker_failure

    def delayed_commit(**kwargs):
        entered.set()
        assert release.wait(5), "test did not release failure persistence"
        return original(**kwargs)

    monkeypatch.setattr(history, "persist_worker_failure", delayed_commit)
    gateway = Gateway()
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    emission = asyncio.create_task(supervisor._emit_error(
        gateway, request(), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED",
    ))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert gateway.frames
        assert not emission.done()
        await asyncio.to_thread(_rewind_failed_session, failure_storage, monkeypatch)
    finally:
        release.set()
        await asyncio.wait_for(emission, 10)
    assert history.load_history_records("failed-session") == []
    assert not metadata.get_session_metadata("failed-session", cache_bust=True).get("last_turn_error")


def test_rewind_between_failure_append_and_projection_cannot_resurrect_summary(failure_storage, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = metadata.record_session_turn_error

    def delayed_projection(*args, **kwargs):
        entered.set()
        assert release.wait(5), "test did not release failure projection"
        return original(*args, **kwargs)

    monkeypatch.setattr(metadata, "record_session_turn_error", delayed_projection)
    with ThreadPoolExecutor(max_workers=1) as pool:
        failure = pool.submit(_persist_turn_failure)
        try:
            assert entered.wait(2)
            assert len(history.load_history_records("failed-session")) == 2
            _rewind_failed_session(failure_storage, monkeypatch)
        finally:
            release.set()
        failure.result(timeout=5)
    assert history.load_history_records("failed-session") == []
    assert not metadata.get_session_metadata("failed-session", cache_bust=True).get("last_turn_error")


@pytest.mark.asyncio
async def test_timed_out_failure_thread_cannot_recreate_rewound_history(failure_storage, monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original, timeout = history.persist_worker_failure, asyncio.timeout

    def delayed_commit(**kwargs):
        entered.set()
        assert release.wait(5), "test did not release timed-out persistence"
        try:
            return original(**kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(history, "persist_worker_failure", delayed_commit)
    monkeypatch.setattr(asyncio, "timeout", lambda seconds: timeout(0.05 if seconds == 5.0 else seconds))
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    gateway = Gateway()
    try:
        await supervisor._emit_error(gateway, request(), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED")
        assert entered.is_set() and gateway.frames
        assert not supervisor._failure_history
        assert not finished.is_set()
        await asyncio.to_thread(_rewind_failed_session, failure_storage, monkeypatch)
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 2)
    assert history.load_history_records("failed-session") == []
    assert not metadata.get_session_metadata("failed-session", cache_bust=True).get("last_turn_error")


@pytest.mark.asyncio
async def test_dispatch_after_rewind_captures_new_revision_off_loop(failure_storage, monkeypatch):
    from jiuwenswarm.enterprise.tenant import tenant_identity

    _rewind_failed_session(failure_storage, monkeypatch)
    original, loop_thread = history.get_history_revision, threading.get_ident()
    active = threading.local()

    @contextmanager
    def bind(req):
        active.user = req.user_id
        yield

    def revision(session_id):
        assert threading.get_ident() != loop_thread
        assert active.user == "tenant-owner"
        return original(session_id)

    monkeypatch.setattr(tenant_identity, "bind_control_tenant", bind)
    monkeypatch.setattr(history, "get_history_revision", revision)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._fatal = True
    gateway = Gateway()
    await supervisor.dispatch_parsed_request(
        gateway, request(request_id="new", user_id="tenant-owner"), asyncio.Lock(),
    )
    assert parse_agent_server_wire_unary(gateway.frames[-1]).ok is False
    assert history.load_history_records("failed-session")[-1]["id"] == "new:worker-error"


@pytest.mark.asyncio
async def test_stopped_supervisor_cannot_forward_after_revision_read(sessions, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    frames = []

    async def revision(req):
        entered.set()
        await release.wait()
        return 0

    async def send(frame):
        frames.append(frame)

    loop = asyncio.create_task(asyncio.Event().wait())
    supervisor._loop_task = loop
    monkeypatch.setattr(supervisor, "_capture_failure_history_revision", revision)
    monkeypatch.setattr(supervisor, "_published_ipc", lambda worker_id: SimpleNamespace(send=send))
    gateway = Gateway()
    pending = asyncio.create_task(supervisor.dispatch_parsed_request(gateway, request(), asyncio.Lock()))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        release.set()
        await asyncio.wait_for(pending, 1)
        assert frames == []
        assert parse_agent_server_wire_unary(gateway.frames[-1]).payload["code"] == "RUNTIME_FAILED"
        assert len(records(sessions)) == 1
    finally:
        release.set()
        pending.cancel()
        loop.cancel()
        await asyncio.gather(pending, loop, return_exceptions=True)


@pytest.mark.asyncio
async def test_dispatch_and_durable_failure_survive_default_pool_saturation(sessions, monkeypatch):
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="blocked-default-history")
    loop.set_default_executor(pool)
    entered, release = threading.Event(), threading.Event()
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())

    def block():
        entered.set()
        assert release.wait(10), "test did not release the default executor"

    async def send(frame):
        await supervisor._fail_pending("runtime worker closed", code="WORKER_CLOSED")

    monkeypatch.setattr(supervisor, "_published_ipc", lambda worker_id: SimpleNamespace(send=send))
    blocker = loop.run_in_executor(None, block)
    gateway = Gateway()
    try:
        async with asyncio.timeout(2):
            while not entered.is_set():
                await asyncio.sleep(0.005)
        await asyncio.wait_for(supervisor.dispatch_parsed_request(gateway, request(), asyncio.Lock()), 2)
        assert not blocker.done()
        assert history.load_history_records("failed-session")[-1]["id"] == "turn:worker-error"
        assert metadata.get_session_metadata("failed-session", cache_bust=True)["last_turn_error"]
        assert parse_agent_server_wire_unary(gateway.frames[-1]).payload["code"] == "WORKER_CLOSED"
    finally:
        release.set()
        await blocker
        writes = [task for pending in supervisor._failure_history.values() for task in pending]
        if writes:
            await asyncio.gather(*writes)


@pytest.mark.asyncio
async def test_slow_failure_writes_do_not_block_revision_reads(sessions, monkeypatch):
    release = threading.Event()
    entered = []
    original = history.persist_worker_failure

    def blocked(**kwargs):
        entered.append(kwargs["request_id"])
        assert release.wait(5), "test did not release the failure writers"
        return original(**kwargs)

    monkeypatch.setattr(history, "persist_worker_failure", blocked)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    emissions = [asyncio.create_task(supervisor._emit_error(
        Gateway(), request(request_id=f"write-{i}"), asyncio.Lock(), "runtime worker closed", code="WORKER_CLOSED",
    )) for i in range(4)]
    try:
        async with asyncio.timeout(2):
            while len(entered) < 4:
                await asyncio.sleep(0.005)
        emissions[0].cancel()
        await asyncio.gather(emissions[0], return_exceptions=True)
        assert await asyncio.wait_for(supervisor._capture_failure_history_revision(request()), 1) == 0
        assert all(not task.done() for task in emissions[1:])
    finally:
        release.set()
        await asyncio.gather(*emissions, return_exceptions=True)
        writes = [task for pending in supervisor._failure_history.values() for task in pending]
        if writes:
            await asyncio.gather(*writes)
    assert {row["request_id"] for row in history.load_history_records("failed-session")
            if row.get("supervisor_failure_record")} == {f"write-{i}" for i in range(4)}


@pytest.mark.parametrize("next_turn", [False, True])
def test_rewind_fences_queued_user_metadata_and_keeps_new_turn_updates(failure_storage, monkeypatch, next_turn):
    from jiuwenswarm.agents.harness.common import session_ops_service as ops

    monkeypatch.setattr(ops, "get_agent_sessions_dir", lambda: failure_storage)
    assert _persist_turn_failure() is not None
    assert metadata.flush_pending_writes(10)
    entered, release = threading.Event(), threading.Event()
    original = metadata._write_metadata_sync

    def delayed(session_id, value, options=None):
        if session_id == "failed-session" and value.get("last_user_message_at") == 200.0:
            entered.set()
            assert release.wait(5), "test did not release old user metadata"
        return original(session_id, value, options)

    monkeypatch.setattr(metadata, "_write_metadata_sync", delayed)
    _append_second_user()
    try:
        assert entered.wait(2)
        result = ops.rewind_session(session_id="failed-session", turn_index=2)
        assert result["remaining_records"] == 2
        # The pending old write must not mask the durable projection in cache.
        for bust in (False, True):
            current = metadata.get_session_metadata("failed-session", cache_bust=bust)
            assert current["last_user_message_at"] == 100.0
            assert current["last_turn_error"]["request_id"] == "turn"
        if next_turn:
            history.append_history_record(
                session_id="failed-session", request_id="third", channel_id="web",
                role="user", content="Continue after rewind", timestamp=300.0,
            )
            assert history.flush_pending_writes(10)
            assert metadata.get_session_metadata("failed-session")["last_user_message_at"] == 300.0
    finally:
        release.set()
        assert metadata.flush_pending_writes(10)
    info = to_session_info(metadata.get_session_metadata("failed-session", cache_bust=True))
    assert info["last_user_message_at"] == (300.0 if next_turn else 100.0)
    assert info["last_turn_error"]["request_id"] == "turn"
    if next_turn:
        revision = history.get_history_revision("failed-session")
        assert _persist_turn_failure("third", 301.0, history_revision=revision) is not None
        current = metadata.get_session_metadata("failed-session", cache_bust=True)
        assert current["last_turn_error"]["request_id"] == "third"


@pytest.mark.parametrize("clear_cache", [False, True])
@pytest.mark.parametrize("write_mode", ["queued", "sync", "full"])
def test_old_snapshot_after_rewind_cannot_restore_user_time(
    failure_storage, monkeypatch, clear_cache, write_mode,
):
    import queue

    assert _persist_turn_failure() is not None
    _append_second_user()
    assert metadata.flush_pending_writes(10)
    stale = metadata.get_session_metadata("failed-session", cache_bust=True).copy()
    stale["title"] = "Rename may still commit"
    _rewind_failed_session(failure_storage, monkeypatch, turn_index=2)
    if clear_cache:
        metadata.remove_session_metadata_cache("failed-session")
    entered, release = threading.Event(), threading.Event()
    original = metadata._write_metadata_sync

    def delayed(session_id, value, options=None):
        if write_mode == "queued":
            entered.set()
            assert release.wait(5), "test did not release the late snapshot"
        return original(session_id, value, options)

    monkeypatch.setattr(metadata, "_write_metadata_sync", delayed)
    try:
        with monkeypatch.context() as patch:
            if write_mode == "full":
                def full(item):
                    raise queue.Full
                patch.setattr(metadata._METADATA_QUEUE, "put_nowait", full)
            metadata._enqueue_write("failed-session", stale, sync_write=write_mode == "sync")
        if write_mode == "queued":
            assert entered.wait(2)
        assert metadata.get_session_metadata("failed-session")["last_user_message_at"] == 100.0
    finally:
        release.set()
        assert metadata.flush_pending_writes(10)
    current = metadata.get_session_metadata("failed-session", cache_bust=True)
    assert current["last_user_message_at"] == 100.0
    assert current["last_turn_error"]["request_id"] == "turn"
    assert current["title"] == "Rename may still commit"


def test_old_write_receipt_cannot_cache_removed_user_time(sessions, monkeypatch):
    assert _persist_turn_failure() is not None
    _append_second_user()
    assert metadata.flush_pending_writes(10)
    written_before_rewind = metadata.get_session_metadata("failed-session", cache_bust=True).copy()
    _rewind_failed_session(sessions, monkeypatch, turn_index=2)
    # An independent process has no cache observation of the rewind.
    metadata.remove_session_metadata_cache("failed-session")
    metadata._refresh_written_cache("failed-session", written_before_rewind, metadata._MetadataWriteOptions())
    assert metadata.get_session_metadata("failed-session")["last_user_message_at"] == 100.0


def test_metadata_read_snapshot_is_not_bound_to_a_newer_disk_stamp(sessions, monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle as lc

    path = sessions / "failed-session/metadata.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    old["last_user_message_at"] = 200.0
    lc.atomic_json(path, old)
    raw_before = path.read_text(encoding="utf-8")
    replacement = {**old, "history_revision": 1, "last_user_message_at": 100.0}
    metadata.remove_session_metadata_cache("failed-session")
    decode = json.loads
    replaced = False

    def decode_and_replace(raw, *args, **kwargs):
        nonlocal replaced
        result = decode(raw, *args, **kwargs)
        if raw == raw_before and not replaced:
            replaced = True
            # Replace after the reader captured bytes, before cache publication.
            lc.atomic_json(path, replacement)
        return result

    monkeypatch.setattr(metadata.json, "loads", decode_and_replace)
    assert metadata._read_metadata("failed-session")["last_user_message_at"] == 200.0
    assert replaced
    assert metadata._read_metadata("failed-session")["last_user_message_at"] == 100.0
