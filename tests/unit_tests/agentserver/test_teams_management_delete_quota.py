# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Behavior tests for quota cleanup on the TeamsManagement delete path."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.session_delete import TeamDeleteResult
from jiuwenswarm.server.management.teams import TeamsManagement


def _request() -> AgentRequest:
    return AgentRequest(
        request_id="req-team-delete",
        channel_id="web",
        req_method=ReqMethod.TEAM_DELETE,
        params={"mode": "team", "team_name": "team-a", "user_id": "demo-user"},
    )


def _host(delete_result: TeamDeleteResult):
    runtime = SimpleNamespace(delete_team=AsyncMock(return_value=delete_result))
    services = SimpleNamespace(
        encode_response=lambda resp, response_id=None: resp,
        send=AsyncMock(),
    )
    return SimpleNamespace(
        _execution_runtime=lambda: runtime,
        services=services,
    )


def _record_purges(monkeypatch, *, fail: bool = False):
    calls = []

    async def _run_team_store(fn, /, **kwargs):
        calls.append(kwargs)
        if fail:
            raise RuntimeError("team store unavailable")
        return None

    monkeypatch.setattr(
        "jiuwenswarm.infrastructure.db.team_store_actor.run_team_store",
        _run_team_store,
    )
    return calls


@pytest.mark.asyncio
async def test_management_partial_delete_purges_removed_sessions_only(monkeypatch):
    host = _host(
        TeamDeleteResult(
            ok=False,
            team_name="team-a",
            session_ids=("s1", "s2"),
            failed_session_ids=("s3",),
            recovery_required=True,
        )
    )
    purges = _record_purges(monkeypatch)

    await TeamsManagement(host)._handle_team_delete(object(), _request(), asyncio.Lock())

    assert purges == [
        {
            "session_id": "s1",
            "team_name": "",
            "owner_user_id": "demo-user",
            "require_owner": True,
            "session_only": True,
        },
        {
            "session_id": "s2",
            "team_name": "",
            "owner_user_id": "demo-user",
            "require_owner": True,
            "session_only": True,
        },
    ]
    host.services.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_management_full_delete_without_session_ids_falls_back_to_name(monkeypatch):
    host = _host(
        TeamDeleteResult(ok=True, team_name="team-a", deleted=True, session_ids=())
    )
    purges = _record_purges(monkeypatch)

    await TeamsManagement(host)._handle_team_delete(object(), _request(), asyncio.Lock())

    assert purges == [
        {
            "session_id": "",
            "team_name": "team-a",
            "owner_user_id": "demo-user",
            "require_owner": True,
            "session_only": False,
        },
    ]
    host.services.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_management_delete_isolates_quota_release_failure(monkeypatch):
    host = _host(
        TeamDeleteResult(
            ok=True,
            team_name="team-a",
            deleted=True,
            session_ids=("s1",),
        )
    )
    purges = _record_purges(monkeypatch, fail=True)

    await TeamsManagement(host)._handle_team_delete(object(), _request(), asyncio.Lock())

    assert purges == [
        {
            "session_id": "s1",
            "team_name": "",
            "owner_user_id": "demo-user",
            "require_owner": True,
            "session_only": False,
        },
    ]
    host.services.send.assert_awaited_once()
    sent_response = host.services.send.await_args.args[1]
    assert sent_response.ok is True
    assert sent_response.payload == {
        "team_name": "team-a",
        "session_ids": ["s1"],
        "failed_session_ids": [],
        "deleted": True,
        "recovery_required": False,
    }
