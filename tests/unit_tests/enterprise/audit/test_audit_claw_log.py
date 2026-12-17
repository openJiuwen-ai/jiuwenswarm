# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.telemetry.audit import (
    audit_claw_log,
    bind_audit_routing,
    install_audit_emit_provider,
)
from openjiuwen_runtime.foundation.audit import clear_audit_context


def _enable(monkeypatch: pytest.MonkeyPatch, *, gate: bool = True) -> list[dict]:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("HOSTNAME", "agent-pod-1")
    import agent_gateway.enterprise.capabilities.audit.audit_gate as gate_mod

    monkeypatch.setattr(gate_mod, "is_audit_config_enabled", lambda: gate)
    calls: list[dict] = []

    def _log_event(**kwargs):
        calls.append(kwargs)

    import openjiuwen_runtime.foundation.audit as foundation_audit

    monkeypatch.setattr(foundation_audit, "log_event", _log_event)
    return calls


def test_personal_edition_does_not_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    calls = []
    import openjiuwen_runtime.foundation.audit as foundation_audit

    monkeypatch.setattr(foundation_audit, "log_event", lambda **kwargs: calls.append(kwargs))
    audit_claw_log(submdl="sandbox", proc="create_sandbox", success=True)
    assert calls == []


def test_disabled_gate_does_not_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _enable(monkeypatch, gate=False)
    audit_claw_log(submdl="sandbox", proc="create_sandbox", success=True, session_id="s")
    assert calls == []


def test_explicit_route_and_agent_pod_reach_log_event(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _enable(monkeypatch)
    audit_claw_log(
        submdl="file",
        proc="send_file_to_user",
        success=True,
        uid="user-1",
        session_id="session-1",
        request_id="req-1",
        extra={"DSTIP": "127.0.0.1"},
        caller="caller.frame:1",
    )
    assert calls[0]["uid"] == "user-1"
    assert calls[0]["session_id"] == "session-1"
    assert calls[0]["request_id"] == "req-1"
    assert calls[0]["extra"]["agent_pod"] == "agent-pod-1"
    assert calls[0]["extra"]["DSTIP"] == "127.0.0.1"
    assert calls[0]["extra"]["caller"] == "caller.frame:1"


def test_missing_route_falls_back_to_session_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _enable(monkeypatch)
    from openjiuwen_runtime.foundation.audit import bind_routing

    bind_routing(
        session_id="session-2",
        user_id="user-2",
        request_id="req-2",
        group_id="group-2",
        bot_id="bot-2",
        channel_id="web",
    )
    try:
        audit_claw_log(submdl="agent", proc="skill_authorize", success=False, session_id="session-2")
    finally:
        clear_audit_context()
    assert calls[0]["uid"] == "user-2"
    assert calls[0]["request_id"] == "req-2"
    assert calls[0]["group_id"] == "group-2"
    assert calls[0]["bot_id"] == "bot-2"
    assert calls[0]["success"] is False


def test_create_sandbox_resolves_uid_and_txn_seq_from_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cleared request leaves only session_id; routing supplies UID and txn_seq."""
    calls = _enable(monkeypatch)
    from openjiuwen_runtime.foundation.audit import bind_routing

    bind_routing(
        session_id="web_sess_route",
        user_id="user-route",
        request_id="req_route",
        channel_id="web",
    )
    try:
        audit_claw_log(
            submdl="sandbox",
            proc="create_sandbox",
            success=True,
            session_id="web_sess_route",
            message="create_sandbox",
        )
    finally:
        clear_audit_context()
    assert calls[0]["uid"] == "user-route"
    assert calls[0]["user_id"] == "user-route"
    assert calls[0]["session_id"] == "web_sess_route"
    assert calls[0]["request_id"] == "req_route"


def test_emit_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch)
    import openjiuwen_runtime.foundation.audit as foundation_audit

    def _boom(**kwargs):
        raise RuntimeError("collector down")

    monkeypatch.setattr(foundation_audit, "log_event", _boom)
    audit_claw_log(submdl="sandbox", proc="delete_sandbox", success=False, uid="system")


def test_bind_audit_routing_personal_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    called = []
    import openjiuwen_runtime.foundation.audit as foundation_audit

    monkeypatch.setattr(foundation_audit, "bind_routing", lambda **kwargs: called.append(kwargs))
    bind_audit_routing(SimpleNamespace(session_id="s", user_id="u", request_id="r", channel_id="web"))
    assert called == []


def test_bind_audit_routing_reads_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    called = []
    import openjiuwen_runtime.foundation.audit as foundation_audit

    monkeypatch.setattr(foundation_audit, "bind_routing", lambda **kwargs: called.append(kwargs))
    bind_audit_routing(SimpleNamespace(
        session_id="s",
        user_id="u",
        request_id="r",
        channel_id="web",
        metadata={"group_id": "g", "bot_id": "b"},
        params={},
    ))
    assert called == [{
        "session_id": "s",
        "user_id": "u",
        "request_id": "r",
        "group_id": "g",
        "bot_id": "b",
        "channel_id": "web",
    }]


def test_install_registers_audit_emit(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_gateway.common.external_providers as providers

    seen = {}

    def _register(domain, impl):
        seen["domain"] = domain
        seen["impl"] = impl

    monkeypatch.setattr(providers, "register", _register)
    install_audit_emit_provider()
    assert seen["domain"] == providers.AUDIT_EMIT_DOMAIN
    assert seen["impl"].audit_claw_log is audit_claw_log


def test_install_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_gateway.common.external_providers as providers

    def _register(domain, impl):
        raise RuntimeError("registry closed")

    monkeypatch.setattr(providers, "register", _register)
    install_audit_emit_provider()
