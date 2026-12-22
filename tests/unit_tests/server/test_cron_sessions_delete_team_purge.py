"""cron.sessions.delete must drop enterprise team occupancy after a successful delete."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers.session import handle_cron_sessions_delete


class _RecordingSink:
    def __init__(self) -> None:
        self.responses = []

    async def send_response(self, response) -> None:
        self.responses.append(response)


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent = []

    async def send(self, payload) -> None:
        self.sent.append(payload)


def _cron_delete_payload() -> dict:
    return {
        "cron_id": "job_team",
        "succeeded_count": 1,
        "failed_count": 1,
        "results": [
            {"session_id": "cron_ok", "ok": True, "accepted": True},
            {"session_id": "cron_busy", "ok": False, "code": "SESSION_BUSY"},
            {"ok": True},
        ],
    }


def _patch_purge(monkeypatch) -> list[str]:
    purged: list[str] = []

    async def _run_team_store(fn, **kwargs):
        purged.append(str(kwargs.get("session_id") or ""))
        return None

    monkeypatch.setattr(
        "jiuwenswarm.infrastructure.db.team_store_actor.run_team_store",
        _run_team_store,
    )
    return purged


@pytest.mark.asyncio
async def test_http_cron_sessions_delete_purges_successful_team_sessions(monkeypatch):
    purged = _patch_purge(monkeypatch)

    class _Service:
        def __init__(self, runtime) -> None:
            self.runtime = runtime

        async def delete_cron_sessions(self, cron_id, channel_id):
            assert cron_id == "job_team"
            assert channel_id == "__cron__"
            return _cron_delete_payload()

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_archive.SessionArchiveService",
        _Service,
    )
    sink = _RecordingSink()
    ctx = RequestContext(
        request=AgentRequest(
            request_id="req-cron-del",
            channel_id="__cron__",
            req_method=ReqMethod.CRON_SESSIONS_DELETE,
            params={"cron_id": "job_team"},
        ),
        sink=sink,
        connection_id="http",
        services=SimpleNamespace(execution_runtime=lambda: object()),
    )

    await handle_cron_sessions_delete(ctx)

    assert sink.responses[0].ok is True
    assert sink.responses[0].payload["succeeded_count"] == 1
    assert purged == ["cron_ok"]


@pytest.mark.asyncio
async def test_http_cron_sessions_delete_skips_purge_when_archive_fails(monkeypatch):
    purged = _patch_purge(monkeypatch)

    class _Service:
        def __init__(self, runtime) -> None:
            self.runtime = runtime

        async def delete_cron_sessions(self, cron_id, channel_id):
            raise RuntimeError("archive unavailable")

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_archive.SessionArchiveService",
        _Service,
    )
    sink = _RecordingSink()
    ctx = RequestContext(
        request=AgentRequest(
            request_id="req-cron-del-fail",
            channel_id="__cron__",
            req_method=ReqMethod.CRON_SESSIONS_DELETE,
            params={"cron_id": "job_team"},
        ),
        sink=sink,
        connection_id="http",
        services=SimpleNamespace(execution_runtime=lambda: object()),
    )

    await handle_cron_sessions_delete(ctx)

    assert sink.responses[0].ok is False
    assert purged == []


@pytest.mark.asyncio
async def test_ws_cron_sessions_delete_purges_successful_team_sessions(monkeypatch):
    purged = _patch_purge(monkeypatch)

    class _Service:
        async def delete_cron_sessions(self, cron_id, channel_id):
            return _cron_delete_payload()

    server = object.__new__(agent_ws_server.AgentWebSocketServer)
    server._archive_service = _Service()
    monkeypatch.setattr(
        agent_ws_server,
        "encode_agent_response_for_wire",
        lambda resp, response_id: {
            "response_id": response_id,
            "payload": resp.payload,
            "ok": resp.ok,
        },
    )
    request = AgentRequest(
        request_id="req-cron-del-ws",
        channel_id="__cron__",
        req_method=ReqMethod.CRON_SESSIONS_DELETE,
        params={"cron_id": "job_team"},
    )
    ws = _FakeWebSocket()
    handled = await server._handle_lifecycle_request(ws, request, asyncio.Lock())

    assert handled is True
    assert purged == ["cron_ok"]
