# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for enterprise external team event relay URL resolution."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from openjiuwen.agent_teams.schema.team import ExternalCliAgentSpec, ExternalCliMemberSpec

from jiuwenswarm.agents.swarm.assembly import (
    _ensure_external_team_transport,
    _external_team_publish_url,
)
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


class _FakeTransportSpec:
    def __init__(self, transport_type: str, params: dict[str, str]) -> None:
        self.type = transport_type
        self.params = params

    def model_copy(self, *, update: dict) -> "_FakeTransportSpec":
        return _FakeTransportSpec(
            update.get("type", self.type),
            update.get("params", self.params),
        )


def test_enterprise_team_publish_url_attaches_tenant_triple(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.delenv("TEAM_EVENT_GATEWAY_WS_URL", raising=False)
    monkeypatch.setenv("WEB_SERVER_DEFAULT_GATEWAY_WS", "wss://gw.internal:9443/ws/?existing=1")

    with TenantContext.scoped("tk-a", group_id="grp-a", bot_id="bot-1", user_id="usr-alice"):
        url = _external_team_publish_url("web")

    parsed = urlsplit(url)
    assert parsed.scheme == "wss"
    assert parsed.netloc == "gw.internal:9443"
    assert parsed.path == "/ws"
    qs = parse_qs(parsed.query)
    assert qs["existing"] == ["1"]
    assert qs["group_id"] == ["grp-a"]
    assert qs["bot_id"] == ["bot-1"]
    assert qs["user_id"] == ["usr-alice"]


def test_enterprise_team_publish_url_fails_closed_without_endpoint_or_triple(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.delenv("TEAM_EVENT_GATEWAY_WS_URL", raising=False)
    monkeypatch.delenv("WEB_SERVER_DEFAULT_GATEWAY_WS", raising=False)

    with TenantContext.scoped("tk-a", group_id="grp-a", bot_id="bot-1", user_id="usr-alice"):
        with pytest.raises(ValueError, match="configured Gateway WebSocket endpoint"):
            _external_team_publish_url("web")

    monkeypatch.setenv("TEAM_EVENT_GATEWAY_WS_URL", "http://not-ws.internal/ws")
    with TenantContext.scoped("tk-a", group_id="grp-a", bot_id="bot-1", user_id="usr-alice"):
        with pytest.raises(ValueError, match="configured Gateway WebSocket endpoint"):
            _external_team_publish_url("web")

    monkeypatch.setenv("TEAM_EVENT_GATEWAY_WS_URL", "ws://gw.internal:19000/ws")
    with TenantContext.scoped("tk-empty", group_id="", bot_id="", user_id=""):
        with pytest.raises(ValueError, match="active group, bot, and user"):
            _external_team_publish_url("web")


def test_enterprise_ensure_external_team_transport_updates_existing_hybrid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setenv("TEAM_EVENT_GATEWAY_WS_URL", "ws://gw.internal:19000")
    spec = SimpleNamespace(
        team_name="team-1",
        external_transport=_FakeTransportSpec("hybrid", {"team_name": "team-1"}),
    )

    with TenantContext.scoped("tk-a", group_id="grp-a", bot_id="bot-1", user_id="usr-alice"):
        _ensure_external_team_transport(spec, "web")

    publish_url = spec.external_transport.params["external_publish_url"]
    assert "group_id=grp-a" in publish_url
    assert "bot_id=bot-1" in publish_url
    assert "user_id=usr-alice" in publish_url
    assert urlsplit(publish_url).path == "/ws"


def test_personal_edition_team_publish_url_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    monkeypatch.setenv("TEAM_EVENT_GATEWAY_WS_URL", "ws://127.0.0.1:19999/custom")
    assert _external_team_publish_url("web") == "ws://127.0.0.1:19999/custom"


def test_enterprise_inprocess_team_without_external_members_does_not_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.delenv("TEAM_EVENT_GATEWAY_WS_URL", raising=False)
    monkeypatch.delenv("WEB_SERVER_DEFAULT_GATEWAY_WS", raising=False)
    spec = SimpleNamespace(
        team_name="pure-inprocess-team",
        leader=SimpleNamespace(),
        external_cli_agents=[],
        predefined_members=[],
        external_transport=None,
    )

    _ensure_external_team_transport(spec, "web")
    assert spec.external_transport is None


def test_enterprise_team_with_external_member_fails_closed_and_redacts_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.delenv("TEAM_EVENT_GATEWAY_WS_URL", raising=False)
    monkeypatch.delenv("WEB_SERVER_DEFAULT_GATEWAY_WS", raising=False)
    external_spec = SimpleNamespace(
        team_name="hybrid-team",
        leader=SimpleNamespace(),
        external_cli_agents=[ExternalCliAgentSpec(cli_agent="claude")],
        predefined_members=[],
        external_transport=None,
    )

    with TenantContext.scoped("tk-a", group_id="grp-secret", bot_id="bot-secret", user_id="usr-secret"):
        with pytest.raises(ValueError, match="hybrid-team"):
            _ensure_external_team_transport(external_spec, "web")

    member_spec = SimpleNamespace(
        team_name="member-hybrid-team",
        leader=SimpleNamespace(),
        external_cli_agents=[],
        predefined_members=[
            ExternalCliMemberSpec(
                member_name="ext-1",
                display_name="Ext",
                desc="d",
                external_cli=ExternalCliAgentSpec(cli_agent="codex"),
            )
        ],
        external_transport=None,
    )
    with TenantContext.scoped("tk-a", group_id="grp-secret", bot_id="bot-secret", user_id="usr-secret"):
        with pytest.raises(ValueError, match="member-hybrid-team"):
            _ensure_external_team_transport(member_spec, "web")

    monkeypatch.setenv("TEAM_EVENT_GATEWAY_WS_URL", "wss://gw.internal:9443/ws")
    with caplog.at_level(logging.INFO, logger="jiuwenswarm.agents.swarm.assembly"):
        with TenantContext.scoped("tk-a", group_id="grp-secret", bot_id="bot-secret", user_id="usr-secret"):
            _ensure_external_team_transport(external_spec, "web")

    assert external_spec.external_transport is not None
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert "hybrid-team" in log_text
    assert "grp-secret" not in log_text
    assert "bot-secret" not in log_text
    assert "usr-secret" not in log_text
    assert "wss://gw.internal:9443" not in log_text
