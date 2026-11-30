# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Front-observed Worker failures survive reconnect and fresh history queries."""

import asyncio
import json
import threading
from contextlib import contextmanager

import pytest
from e2a.wire_codec import parse_agent_server_wire_unary

from jiuwenswarm.common import utils
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod, SESSION_REQUEST_COMPLETED_EVENT
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.lifecycle import Readiness
from jiuwenswarm.server.runtime.session import session_history as history
from jiuwenswarm.server.runtime.session import session_metadata as metadata
from jiuwenswarm.server.runtime.session.session_info import to_session_info
from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor


@pytest.fixture
def sessions(monkeypatch, tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(utils, "get_agent_sessions_dir", lambda: root)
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
async def test_worker_failure_survives_new_supervisor_and_history_query(sessions, disconnected):
    gateway = Gateway(disconnected=disconnected)
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    await supervisor._emit_error(gateway, request(), asyncio.Lock(), "runtime worker closed")
    # Repeated delivery, including from a fresh Front, has one durable identity.
    fresh = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    await fresh._emit_error(gateway, request(), asyncio.Lock(), "runtime worker closed")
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
    await supervisor._emit_error(Gateway(), request(), asyncio.Lock(), "runtime worker stopped")
    assert len(records(sessions)) == 1


@pytest.mark.asyncio
async def test_persistence_failure_still_delivers_live_error(sessions, monkeypatch):
    def fail(**kwargs):
        raise OSError("disk unavailable")
    monkeypatch.setattr(history, "persist_worker_failure", fail)
    gateway = Gateway()
    await RuntimeSupervisor(Readiness(), forwarder=EventForwarder())._emit_error(
        gateway, request(), asyncio.Lock(), "runtime worker closed")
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
        Gateway(), request(user_id="tenant-owner"), asyncio.Lock(), "runtime worker closed")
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
