from __future__ import annotations

import asyncio
import calendar
from contextlib import closing
from pathlib import Path
import inspect
import json
import sqlite3
import time
from types import SimpleNamespace
from typing import Any

import pytest

from a4p.user_authorizer import approve_user_mandate
from a4p.types import (
    IntentAuthorizationResponse,
    UserAuthorizationResponse,
)
from openjiuwen.core.foundation.tool import ToolExposure

from jiuwenswarm.agents.harness.common.a4p import runtime as a4p_runtime
from jiuwenswarm.agents.harness.common.a4p import rpc as a4p_rpc
from jiuwenswarm.agents.harness.common.a4p.authorizer import (
    WebAuthorizationRequest,
    WebAuthorizerBroker,
)
from jiuwenswarm.agents.harness.common.a4p.cron_token_store import (
    CRON_INTENT_TOKENS_DB_FILENAME,
    SQLiteCronIntentTokenStore,
)
from jiuwenswarm.agents.harness.common.a4p.execution_context import (
    AUTHORIZATION_EXECUTION_CONTEXTS,
    AuthorizationExecutionContext,
    AuthorizerRoute,
    build_authorization_execution_context,
)
from jiuwenswarm.agents.harness.common.tools import a4p_tools as a4p_tools_module
from jiuwenswarm.agents.harness.common.a4p.runtime import (
    A4PIdentity,
    A4PRuntime,
    DEFAULT_CRON_INTENT_VALIDITY_SECONDS,
    INTERNAL_A4P_USER_ID,
    is_a4p_enabled,
    resolve_a4p_identity,
)
from jiuwenswarm.agents.harness.common.tools.a4p_tools import (
    _normalize_actions,
    get_tools,
    request_a4p_intent_authorization,
)
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod


@pytest.fixture(autouse=True)
def _isolate_a4p_runtime_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    monkeypatch.setattr(a4p_runtime, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(a4p_runtime, "_session_a4p_gates", {})
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    a4p_runtime.reset_a4p_runtime_for_tests()
    yield
    AUTHORIZATION_EXECUTION_CONTEXTS.clear()
    a4p_runtime.reset_a4p_runtime_for_tests()


def _activate_execution_context(
    *,
    session_id: str = "session-1",
    channel_id: str = "web",
    request_id: str = "request-1",
    user_id: str = "",
    metadata: dict[str, Any] | None = None,
) -> AuthorizerRoute | None:
    route = (
        AuthorizerRoute(
            session_id=session_id,
            app_id="default",
            agent_ref_mode="agent",
            agent_ref_id="agent-1",
        )
        if channel_id == "web"
        else None
    )
    AUTHORIZATION_EXECUTION_CONTEXTS.activate(
        AuthorizationExecutionContext(
            request_id=request_id,
            session_id=session_id,
            user_id=user_id,
            channel_id=channel_id,
            agent_id="agent-1",
            metadata=dict(metadata or {}),
            authorizer_route=route,
        )
    )
    return route


def test_background_goal_does_not_create_authorizer_route() -> None:
    request = SimpleNamespace(
        request_id="goal-1",
        session_id="session-1",
        channel_id="web",
        req_method=ReqMethod.COMMAND_GOAL,
        params={"action": "resume"},
        metadata={"app_id": "default", "ws_id": "ws-1"},
        agent_ref={"mode": "agent", "id": "main"},
    )

    context = build_authorization_execution_context(
        request,
        agent_id="main_agent",
        mode="agent",
    )

    assert context.authorizer_route is None
    assert context.is_interactive_web is False


def test_authorizer_route_preserves_logical_agent_reference() -> None:
    request = SimpleNamespace(
        request_id="request-1",
        session_id="session-1",
        channel_id="web",
        req_method=ReqMethod.CHAT_SEND,
        params={"user_id": "untrusted-param"},
        user_id="trusted-user",
        metadata={"app_id": "app-1", "ws_id": "ws-1", "user_id": "untrusted-metadata"},
        agent_ref={"mode": "team", "id": "research"},
    )

    context = build_authorization_execution_context(
        request,
        agent_id="main_agent",
        mode="agent",
    )

    assert context.user_id == "trusted-user"
    assert context.authorizer_route == AuthorizerRoute(
        session_id="session-1",
        app_id="app-1",
        agent_ref_mode="team",
        agent_ref_id="research",
        ws_id="ws-1",
    )


def test_a4p_default_disabled() -> None:
    assert is_a4p_enabled({}) is False
    assert is_a4p_enabled({"a4p": {"enabled": False}}) is False


def test_a4p_enabled_is_the_only_feature_flag() -> None:
    assert is_a4p_enabled({"a4p": {"enabled": True}}) is True
    assert (
        is_a4p_enabled({"a4p": {"enabled": True, "intent_authorization_enabled": False}})
        is True
    )


@pytest.mark.parametrize("permissions,expected", [
    ({}, True),
    ({"enabled": True, "mode": "manual"}, True),
    ({"enabled": True, "mode": "auto"}, False),
    ({"enabled": True, "mode": " AUTO "}, False),
    ({"enabled": False, "mode": "manual"}, False),
    ({"enabled": False, "mode": "auto"}, False),
])
def test_a4p_preauthorization_requires_default_permissions(permissions, expected):
    config = {"a4p": {"enabled": True}, "permissions": permissions}
    assert a4p_runtime.is_a4p_preauthorization_active(config) is expected
    assert is_a4p_enabled(config) is True
    config["a4p"]["enabled"] = False
    assert a4p_runtime.is_a4p_preauthorization_active(config) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("permissions", [
    {"enabled": True, "mode": "auto"},
    {"enabled": False, "mode": "manual"},
])
async def test_a4p_tool_rejects_nondefault_permissions(monkeypatch, permissions):
    monkeypatch.setattr(
        a4p_tools_module, "get_config",
        lambda: {"a4p": {"enabled": True}, "permissions": permissions},
    )
    result = await request_a4p_intent_authorization(
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        _session_id="session-1",
    )
    assert result["ok"] is False
    assert result["code"] == "A4P_DISABLED"


def test_a4p_tool_schema_exposes_only_security_critical_params(monkeypatch) -> None:
    monkeypatch.setattr(a4p_tools_module, "resolved_runtime_language", lambda: "en")
    tool_card = get_tools()[0].card
    assert tool_card.exposure is ToolExposure.DIRECT
    assert "exposure" in tool_card.model_fields_set
    assert tool_card.parallel_safe is False
    actions_schema = tool_card.input_params["properties"]["actions"]
    action_schema = actions_schema["items"]
    properties = action_schema["properties"]
    assert properties["name"]["enum"] == list(a4p_tools_module.get_a4p_supported_action_names())
    assert len(properties["name"]["enum"]) == 10
    assert "cron_toggle_job" not in properties["name"]["enum"]

    for guidance in (
        "Before reading, listing, searching, writing or running Shell commands",
        "Do not read files first to prepare authorization",
        "filters session actions already allowed by policy or covered by valid tokens",
        "authorizationRequired=false",
        "permittedActions, unapprovedActions and deniedActions",
        "bash, mcp_exec_command, create_terminal, write_file, edit_file, acp_chat",
        "only the current stage",
        "Reuse approved scopes when runtime values match",
        "current Web session",
        "existing disabled cron job",
        "cron authorization cannot be staged",
        "Execute only permittedActions",
        "until every planned action is permitted",
        "does not execute actions",
        "approved may be false",
        "interactive Web session",
    ):
        assert guidance in tool_card.description
    for workflow_rule in (
        "Normal Web selection rule",
        "two or more total calls",
        "MUST call this before any of those tools",
        "One setup call plus N repeated or batch calls counts as N+1",
        "Cron selection rule",
        "MANDATORY FIRST TOOL",
        "cron_toggle_job",
        "payment",
        "external-operation",
    ):
        assert workflow_rule not in tool_card.description

    assert "candidate tool action scopes" in actions_schema["description"]
    assert "the backend filters session requests" in actions_schema["description"]
    assert action_schema["required"] == ["name", "params"]
    assert "allowExtraParams" not in properties
    assert properties["params"]["type"] == "object"
    assert properties["params"]["minProperties"] == 1
    params_description = properties["params"]["description"]
    assert "security-critical constraints" in params_description
    assert "bash -> command" in params_description
    assert "mcp_exec_command -> command" in params_description
    assert "create_terminal -> cmd" in params_description
    assert "write_file -> file_path" in params_description
    assert "edit_file -> file_path" in params_description
    assert "acp_chat -> agent" in params_description
    assert "file_path must be a concrete filename or a filename glob under a fixed directory" in params_description
    assert "a directory path alone is invalid" in params_description
    assert "Other ordinary call parameters are allowed automatically" in params_description
    assert "/project/**" in params_description
    assert "/project/**/*.md" in params_description
    assert "all subdirectories" in params_description
    assert "cron_get_job" in params_description
    assert "runtime.paths.projectless_tasks_root" in params_description
    assert "project_id" in params_description and "default_code" in params_description
    assert "workspace.tasks_root" not in params_description
    assert "/projects/**/1.txt" in params_description
    assert "authorize each complete exact command by default" in params_description
    assert "cannot absorb whitespace, Shell operators, redirections, or extra arguments" in params_description
    assert "Never use a bare * as the entire parameter" in params_description
    assert "Runtime values need not be known yet if their allowed scope can already be expressed" in params_description
    assert "consolidate related operations" not in params_description
    assert "&&" not in params_description
    assert set(tool_card.input_params["properties"]) == {
        "actions",
        "validitySeconds",
        "cronJobId",
        "reason",
    }
    assert "executionPolicy" not in inspect.signature(
        request_a4p_intent_authorization
    ).parameters
    cron_description = get_tools()[0].card.input_params["properties"]["cronJobId"]["description"]
    assert "existing job must be disabled" in cron_description
    assert "cron_toggle_job" not in cron_description
    reason_description = get_tools()[0].card.input_params["properties"]["reason"]["description"]
    assert reason_description == "Optional display-only explanation; it does not constrain the token."


def test_a4p_file_scope_description_uses_turn_language(monkeypatch) -> None:
    monkeypatch.setattr(a4p_tools_module, "resolved_runtime_language", lambda: "cn")
    actions = get_tools()[0].card.input_params["properties"]["actions"]
    description = actions["items"]["properties"]["params"]["description"]
    assert "全部子目录" in description
    assert "cron_get_job" in description
    assert "runtime.paths.projectless_tasks_root" in description
    assert "project_id" in description and "default_code" in description
    assert "workspace.tasks_root" not in description
    assert "/projects/**/1.txt" in description
    assert "/project/**/*.md" in description
    assert "执行时使用具体路径" in description


@pytest.mark.asyncio
@pytest.mark.parametrize("language, guidance", [("cn", "固定绝对目录"), ("en", "fixed absolute directory")])
async def test_invalid_recursive_scope_reports_localized_guidance(monkeypatch, language, guidance):
    monkeypatch.setattr(a4p_tools_module, "resolved_runtime_language", lambda: language)
    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    _activate_execution_context()
    result = await request_a4p_intent_authorization(
        [{"name": "write_file", "params": {"file_path": "reports/**/*.md"}}], _session_id="session-1",
    )
    assert result["code"] == "A4P_ACTION_SCOPE_INVALID"
    assert result["actionIndex"] == 0
    assert guidance in result["error"]
    assert "reports/" not in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("optional_arguments", [{}, {"validitySeconds": 120, "cronJobId": "job-1"}])
async def test_a4p_tool_translates_wire_parameter_names(monkeypatch, optional_arguments) -> None:
    received = {}

    async def _request(actions, validity_seconds=None, cron_job_id=None, reason=None, *, _session_id=None):
        received.update(
            actions=actions,
            validity_seconds=validity_seconds,
            cron_job_id=cron_job_id,
            reason=reason,
            session_id=_session_id,
        )
        return {"ok": True}

    monkeypatch.setattr(a4p_tools_module, "request_a4p_intent_authorization", _request)
    actions = [{"name": "bash", "params": {"command": "pwd"}}]
    result = await get_tools(" session-1 ")[0].invoke(
        {"actions": actions, "reason": "test", **optional_arguments}
    )

    assert result == {"ok": True}
    assert received == {
        "actions": actions,
        "validity_seconds": optional_arguments.get("validitySeconds"),
        "cron_job_id": optional_arguments.get("cronJobId"),
        "reason": "test",
        "session_id": "session-1",
    }


def test_a4p_identity_resolves_agent_only() -> None:
    identity = resolve_a4p_identity(
        metadata={},
        agent_name="agent-1",
    )

    assert identity.agent_id == "agent-1"


def test_a4p_identity_ignores_user_metadata() -> None:
    identity = resolve_a4p_identity(
        metadata={"user_id": "metadata-user"},
        agent_name="agent-1",
    )

    assert identity == A4PIdentity(agent_id="agent-1")


def test_a4p_identity_metadata_agent_overrides_agent_name() -> None:
    identity = resolve_a4p_identity(
        metadata={"agent_id": "metadata-agent", "principal_user_id": "principal-user"},
        agent_name="agent-1",
    )

    assert identity.agent_id == "metadata-agent"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_signature", [False, True])
async def test_a4p_runtime_prepares_unsigned_intent_mandate(legacy_signature, tmp_path) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True, "require_user_signature": legacy_signature}})
    assert not (tmp_path / "a4p" / "webauthn_credentials.json").exists()

    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": "agent-1",
            "userId": "user-1",
            "intent": {"actions": [{"name": "bash", "params": {"command": "pwd"}}]},
            "validitySeconds": 60,
        }
    )

    assert prepared.mandate is not None
    assert prepared.mandate["userAuthorization"] == {"required": False}


@pytest.mark.asyncio
async def test_a4p_complete_authorization_builds_unsigned_approval() -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    route = _activate_execution_context()
    assert route is not None

    async def _send(*_args, **_kwargs) -> None:
        return None

    runtime.authorizer._send_push = _send
    task = asyncio.create_task(
        runtime.authorizer.request_authorization(
            WebAuthorizationRequest(
                request_id="req-1",
                mandate={
                    "type": "a4p/v1/intent-mandate",
                    "intent": {
                        "actions": [{"name": "bash", "params": {"command": "pwd"}}]
                    },
                    "signatures": {"server": {}, "user": {}},
                },
                signing_options={},
                ui_context={"sessionId": "session-1"},
                route=route,
            )
        )
    )
    await asyncio.sleep(0)

    result = runtime.authorizer.complete("req-1", route)

    assert result["ok"] is True
    response = await task
    assert response.approved is True
    assert response.signedMandate is not None
    assert response.signedMandate["signatures"]["user"] == {}


@pytest.mark.asyncio
async def test_a4p_pending_authorization_is_scoped_to_logical_route() -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    route = _activate_execution_context()
    wrong_route = AuthorizerRoute(
        session_id="other-session",
        app_id="default",
        agent_ref_mode="agent",
        agent_ref_id="agent-1",
    )
    async def _send(*_args, **_kwargs) -> None:
        return None

    runtime.authorizer._send_push = _send
    request = WebAuthorizationRequest(
        request_id="req-1",
        mandate={"mandateId": "req-1", "intent": {"actions": []}},
        signing_options={},
        ui_context={"kind": "intent", "sessionId": "session-1"},
        route=route,
    )
    task = asyncio.create_task(runtime.authorizer.request_authorization(request))
    await asyncio.sleep(0)

    assert runtime.authorizer.pending_for_route(wrong_route)["pending"] is None
    restored = runtime.authorizer.pending_for_route(route)["pending"]
    assert restored["requestId"] == "req-1"
    assert runtime.authorizer.complete("req-1", wrong_route) == {
        "ok": False,
        "error": "A4P authorization route mismatch",
    }
    assert "req-1" in runtime.authorizer._pending
    runtime.authorizer.reject("req-1", route, "done")
    await task


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_mode,canonical_mode", [
    ("agent", "agent.work.normal"),
    ("agent.plan", "agent.work.plan"),
    ("code.normal", "agent.code.normal"),
    ("team", "team.work.normal"),
])
@pytest.mark.parametrize("decision", ["complete", "reject"])
async def test_a4p_rpc_recovers_and_resolves_canonical_chat_authorization(
    monkeypatch, legacy_mode, canonical_mode, decision,
) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    monkeypatch.setattr(a4p_rpc, "is_a4p_enabled", lambda *args, **kwargs: True)
    monkeypatch.setattr(a4p_rpc, "get_a4p_runtime", lambda: runtime)

    async def send_push(*_args, **_kwargs):
        return None

    monkeypatch.setattr(runtime.authorizer, "_send_push", send_push)
    chat = AgentRequest(
        request_id="chat-1", channel_id="web", session_id="session-1",
        req_method=ReqMethod.CHAT_SEND, params={},
        agent_ref={"mode": canonical_mode, "id": "default"},
        metadata={"app_id": "default", "ws_id": "old-connection"},
    )
    route = build_authorization_execution_context(
        chat, agent_id="default", mode=canonical_mode,
    ).authorizer_route
    task = asyncio.create_task(runtime.authorizer.request_authorization(
        WebAuthorizationRequest(
            request_id="intent-1",
            mandate={"mandateId": "intent-1", "intent": {"actions": []}},
            signing_options={}, ui_context={"sessionId": "session-1"}, route=route,
        )
    ))
    await asyncio.sleep(0)
    try:
        def rpc(method):
            return AgentRequest(
                request_id="rpc-1", channel_id="web", session_id="session-1",
                req_method=method, params={"requestId": "intent-1"},
                metadata={
                    "app_id": "default", "ws_id": "new-connection",
                    "agent_ref": {"mode": legacy_mode, "id": "default"},
                },
            )

        recovered = await a4p_rpc.dispatch_a4p_request(rpc(ReqMethod.A4P_AUTHORIZATION_PENDING))
        assert recovered.ok
        assert recovered.payload["pending"]["requestId"] == "intent-1"
        method = (ReqMethod.A4P_AUTHORIZATION_COMPLETE if decision == "complete"
                  else ReqMethod.A4P_AUTHORIZATION_REJECT)
        resolved = await a4p_rpc.dispatch_a4p_request(rpc(method))
        assert resolved.ok
        assert (await task).approved is (decision == "complete")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("different_field,value", [
    ("session_id", "other-session"),
    ("app_id", "other-app"),
    ("agent_ref_id", "other-agent"),
    ("agent_ref_mode", "team.work.normal"),
    ("agent_ref_mode", "agent.code.normal"),
    ("agent_ref_mode", "agent.work.plan"),
])
async def test_a4p_mode_alias_matching_preserves_route_isolation(
    monkeypatch, different_field, value,
) -> None:
    broker = WebAuthorizerBroker()

    async def send_push(*_args, **_kwargs):
        return None

    monkeypatch.setattr(broker, "_send_push", send_push)
    fields = dict(session_id="session-1", app_id="default", agent_ref_id="default")
    route = AuthorizerRoute(**fields, agent_ref_mode="agent.work.normal")
    other = AuthorizerRoute(**{**fields, "agent_ref_mode": "agent", different_field: value})
    task = asyncio.create_task(broker.request_authorization(WebAuthorizationRequest(
        request_id="intent-1", mandate={}, signing_options={},
        ui_context={"sessionId": "session-1"}, route=route,
    )))
    await asyncio.sleep(0)
    try:
        assert broker.pending_for_route(other)["pending"] is None
        assert broker.complete("intent-1", other)["ok"] is False
        assert broker.reject("intent-1", other)["ok"] is False
        assert not task.done()
        assert broker.reject("intent-1", route)["ok"] is True
        await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a4p_route_match_skips_empty_inbound_dims_only(monkeypatch) -> None:
    """Empty inbound app/agent dims may match; filled wrong dims must not."""
    broker = WebAuthorizerBroker()

    async def send_push(*_args, **_kwargs):
        return None

    monkeypatch.setattr(broker, "_send_push", send_push)
    pending_route = AuthorizerRoute(
        session_id="session-1",
        app_id="default",
        agent_ref_mode="agent.work.normal",
        agent_ref_id="agent-1",
    )
    task = asyncio.create_task(broker.request_authorization(WebAuthorizationRequest(
        request_id="intent-1", mandate={}, signing_options={},
        ui_context={"sessionId": "session-1"}, route=pending_route,
    )))
    await asyncio.sleep(0)
    try:
        http_unknown = AuthorizerRoute(
            session_id="session-1",
            app_id="",
            agent_ref_mode="",
            agent_ref_id="",
        )
        assert broker.pending_for_route(http_unknown)["pending"]["requestId"] == "intent-1"
        other_agent = AuthorizerRoute(
            session_id="session-1",
            app_id="default",
            agent_ref_mode="agent.work.normal",
            agent_ref_id="agent-2",
        )
        assert broker.pending_for_route(other_agent)["pending"] is None
        assert broker.complete("intent-1", other_agent)["ok"] is False
        assert broker.complete("intent-1", http_unknown)["ok"] is True
        await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"signedMandate": {"untrusted": True}}, {"assertion": {"id": "untrusted"}}])
async def test_a4p_complete_rpc_rejects_external_authorization(
    monkeypatch: pytest.MonkeyPatch, extra,
) -> None:
    calls: list[str] = []

    class _Authorizer:
        def complete(
            self,
            request_id: str,
            route: AuthorizerRoute,
        ) -> dict:
            assert route.logical_key == ("session-1", "default", "agent.work.normal", "agent-1")
            calls.append(request_id)
            return {"ok": True, "requestId": request_id}

    class _Runtime:
        authorizer = _Authorizer()

    monkeypatch.setattr(a4p_rpc, "is_a4p_enabled", lambda *args, **kwargs: True)
    monkeypatch.setattr(a4p_rpc, "get_a4p_runtime", lambda: _Runtime())

    response = await a4p_rpc.dispatch_a4p_request(
        AgentRequest(
            request_id="rpc-1",
            channel_id="web",
            session_id="session-1",
            req_method=ReqMethod.A4P_AUTHORIZATION_COMPLETE,
            metadata={
                "app_id": "default",
                "agent_ref": {"mode": "agent", "id": "agent-1"},
            },
            params={
                "requestId": "intent-1",
                **extra,
            },
        )
    )

    assert response.ok is False
    assert calls == []


@pytest.mark.asyncio
async def test_a4p_pending_rpc_returns_only_current_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Authorizer:
        def pending_for_route(self, route: AuthorizerRoute) -> dict:
            assert route.logical_key == ("session-1", "default", "agent.work.normal", "agent-1")
            return {"ok": True, "pending": {"requestId": "intent-1"}}

    class _Runtime:
        authorizer = _Authorizer()

    monkeypatch.setattr(a4p_rpc, "is_a4p_enabled", lambda *args, **kwargs: True)
    monkeypatch.setattr(a4p_rpc, "get_a4p_runtime", lambda: _Runtime())
    response = await a4p_rpc.dispatch_a4p_request(
        AgentRequest(
            request_id="rpc-1",
            channel_id="web",
            session_id="session-1",
            req_method=ReqMethod.A4P_AUTHORIZATION_PENDING,
            metadata={
                "app_id": "default",
                "agent_ref": {"mode": "agent", "id": "agent-1"},
            },
        )
    )

    assert response.ok is True
    assert response.payload["pending"]["requestId"] == "intent-1"


@pytest.mark.asyncio
async def test_a4p_pending_rpc_clears_stale_card_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(a4p_rpc, "is_a4p_enabled", lambda *args, **kwargs: False)

    response = await a4p_rpc.dispatch_a4p_request(
        AgentRequest(
            request_id="rpc-1",
            channel_id="web",
            session_id="session-1",
            req_method=ReqMethod.A4P_AUTHORIZATION_PENDING,
        )
    )

    assert response.ok is True
    assert response.payload == {"ok": True, "pending": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cron_job_id", "validity_seconds", "expected_validity"),
    [(None, None, 3600), ("cron-1", None, 2592000),
     (None, 60, 60), ("cron-1", 120, 120)],
)
async def test_a4p_request_intent_authorization_uses_action_only_intent(
    monkeypatch: pytest.MonkeyPatch,
    cron_job_id: str | None,
    validity_seconds: int | None,
    expected_validity: int,
) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    captured: dict[str, dict] = {}

    async def _prepare_intent_authorization(request: dict):
        captured["request"] = request
        return IntentAuthorizationResponse(approved=False)

    monkeypatch.setattr(
        runtime.server,
        "prepare_intent_authorization",
        _prepare_intent_authorization,
    )

    await runtime.request_intent_authorization(
        session_id="session-1",
        channel_id="web",
        authorizer_route=_activate_execution_context(),
        identity=A4PIdentity(agent_id="agent-1"),
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        validity_seconds=validity_seconds,
        cron_job_id=cron_job_id,
    )

    assert captured["request"]["validitySeconds"] == expected_validity
    assert captured["request"]["userId"] == INTERNAL_A4P_USER_ID
    assert captured["request"]["intent"] == {
        "actions": [{"name": "bash", "params": {"command": "pwd"}}],
    }


@pytest.mark.asyncio
async def test_a4p_request_intent_authorization_uses_explicit_prepare_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    seen: dict[str, dict] = {}

    prepare_intent_authorization = runtime.server.prepare_intent_authorization
    complete_intent_authorization = runtime.server.complete_intent_authorization

    async def _prepare(request: dict):
        seen["prepareRequest"] = request
        return await prepare_intent_authorization(request)

    async def _complete(request: dict):
        seen["completeRequest"] = request
        return await complete_intent_authorization(request)

    async def _approve(
        request: WebAuthorizationRequest,
    ) -> UserAuthorizationResponse:
        seen["uiContext"] = request.ui_context
        return UserAuthorizationResponse(
            approved=True,
            signedMandate=approve_user_mandate(request.mandate),
        )

    runtime.authorizer.request_authorization = _approve
    monkeypatch.setattr(runtime.server, "prepare_intent_authorization", _prepare)
    monkeypatch.setattr(runtime.server, "complete_intent_authorization", _complete)

    payload = await runtime.request_intent_authorization(
        session_id="session-1",
        channel_id="web",
        authorizer_route=_activate_execution_context(),
        identity=A4PIdentity(agent_id="agent-1"),
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        validity_seconds=60,
    )

    assert seen["uiContext"]["kind"] == "intent"
    assert seen["uiContext"]["sessionId"] == "session-1"
    assert seen["uiContext"]["channelId"] == "web"
    assert seen["prepareRequest"]["intent"]["actions"][0]["name"] == "bash"
    assert payload["requestId"] == seen["completeRequest"]["signedMandate"]["mandateId"]
    assert seen["completeRequest"]["signedMandate"]["signatures"]["user"] == {}
    assert payload["approved"] is True
    assert runtime._session_tokens["session-1"][0]["tokenId"] == payload["intentToken"]["tokenId"]


@pytest.mark.asyncio
async def test_a4p_request_intent_authorization_rejection_skips_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    complete_called = False
    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": "agent-1",
            "userId": INTERNAL_A4P_USER_ID,
            "intent": {
                "actions": [{"name": "bash", "params": {"command": "pwd"}}]
            },
            "validitySeconds": 60,
        }
    )

    async def _prepare(_request: dict) -> IntentAuthorizationResponse:
        return prepared

    async def _reject(
        _request: WebAuthorizationRequest,
    ) -> UserAuthorizationResponse:
        return UserAuthorizationResponse(
            approved=False,
            rejectReason="User rejected test authorization",
        )

    async def _complete(_request: dict) -> IntentAuthorizationResponse:
        nonlocal complete_called
        complete_called = True
        raise AssertionError("rejected authorization must not be completed")

    monkeypatch.setattr(runtime.server, "prepare_intent_authorization", _prepare)
    monkeypatch.setattr(runtime.server, "complete_intent_authorization", _complete)
    runtime.authorizer.request_authorization = _reject

    payload = await runtime.request_intent_authorization(
        session_id="session-1",
        channel_id="web",
        authorizer_route=_activate_execution_context(),
        identity=A4PIdentity(agent_id="agent-1"),
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        validity_seconds=60,
    )

    assert complete_called is False
    assert payload["approved"] is False
    assert payload["rejectReason"] == "User rejected test authorization"
    assert payload["verificationResult"]["code"] == "AUTHORIZATION_REJECTED"
    assert runtime._session_tokens == {}


@pytest.mark.asyncio
async def test_a4p_cron_authorization_exposes_target_and_uses_cron_validity() -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    seen: dict[str, dict] = {}

    async def _authorize(
        request: WebAuthorizationRequest,
    ) -> UserAuthorizationResponse:
        seen["uiContext"] = request.ui_context
        seen["mandate"] = request.mandate
        return UserAuthorizationResponse(
            approved=False,
            rejectReason="test",
        )

    runtime.authorizer.request_authorization = _authorize
    target = {
        "type": "cronJob",
        "cronJobId": "cron-job-1",
        "name": "daily report",
        "description": "Generate and write the daily report",
        "persistent": True,
        "schedule": {"cronExpression": "0 9 * * *", "timezone": "Asia/Shanghai"},
    }

    await runtime.request_intent_authorization(
        session_id="session-1",
        channel_id="web",
        authorizer_route=_activate_execution_context(),
        identity=A4PIdentity(agent_id="agent-1"),
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        cron_job_id="cron-job-1",
        cron_authorization_target=target,
    )

    assert seen["uiContext"]["cronJobId"] == "cron-job-1"
    assert seen["uiContext"]["authorizationTarget"] == target
    # displayText remains a protocol-mandated field, but JiuwenSwarm no longer
    # renders cron-target details into it (the card renders structured fields).
    assert isinstance(seen["mandate"]["displayText"], str)
    assert "cron-job-1" not in seen["mandate"]["displayText"]
    valid_time = seen["mandate"]["validTime"]
    start = calendar.timegm(time.strptime(valid_time["start"], "%Y-%m-%dT%H:%M:%SZ"))
    end = calendar.timegm(time.strptime(valid_time["end"], "%Y-%m-%dT%H:%M:%SZ"))
    assert end - start == DEFAULT_CRON_INTENT_VALIDITY_SECONDS


@pytest.mark.asyncio
async def test_a4p_tool_rejects_non_web_channel_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    _activate_execution_context(channel_id="__cron__")
    result = await request_a4p_intent_authorization(
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        _session_id="session-1",
    )

    assert result["ok"] is False
    assert result["code"] == "A4P_WEB_SESSION_REQUIRED"


@pytest.mark.asyncio
async def test_a4p_tool_uses_context_activated_after_worker_task_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    proceed = asyncio.Event()
    captured: dict[str, Any] = {}

    class _Runtime:
        async def request_intent_authorization(self, **kwargs):
            captured.update(kwargs)
            return {
                "requestId": "request-1",
                "approved": True,
                "intentToken": {
                    "tokenId": "token-1",
                    "subject": {"type": "agent", "id": "agent:agent-1"},
                    "intent": {"actions": kwargs["actions"]},
                    "expireAt": "2099-01-01T00:00:00Z",
                },
            }

    async def _long_lived_worker() -> dict[str, Any]:
        started.set()
        await proceed.wait()
        return await request_a4p_intent_authorization(
            actions=[{"name": "bash", "params": {"command": "pwd"}}],
            _session_id="session-1",
        )

    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    monkeypatch.setattr(a4p_tools_module, "get_a4p_runtime", lambda: _Runtime())
    worker = asyncio.create_task(_long_lived_worker())
    await started.wait()

    route = _activate_execution_context()
    proceed.set()
    result = await worker

    assert result["ok"] is True
    assert captured["authorizer_route"] == route


@pytest.mark.asyncio
async def test_cancelled_authorization_wait_removes_pending_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = A4PRuntime(
        {
            "a4p": {
                "enabled": True,
            }
        }
    )

    async def _send(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(runtime.authorizer, "_send_push", _send)
    route = _activate_execution_context()
    assert route is not None
    request = WebAuthorizationRequest(
        request_id="pending-1",
        mandate={"mandateId": "pending-1"},
        signing_options={},
        ui_context={"sessionId": "session-1", "kind": "intent"},
        route=route,
    )
    task = asyncio.create_task(runtime.authorizer.request_authorization(request))
    await asyncio.sleep(0)

    assert "pending-1" in runtime.authorizer._pending
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert runtime.authorizer._pending == {}


@pytest.mark.asyncio
async def test_disabling_a4p_cancels_pending_and_pushes_terminal_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    monkeypatch.setattr(a4p_runtime, "_runtime", runtime)
    route = _activate_execution_context()
    assert route is not None
    sent: list[dict[str, Any]] = []

    class _Server:
        async def send_push(self, message: dict[str, Any]) -> None:
            sent.append(message)

    class _AgentWebSocketServer:
        @staticmethod
        def get_instance() -> _Server:
            return _Server()

    from jiuwenswarm.common import host_services
    monkeypatch.setattr(host_services, "_runtime_push_handler", _Server().send_push)
    task = asyncio.create_task(
        runtime.authorizer.request_authorization(
            WebAuthorizationRequest(
                request_id="pending-disable",
                mandate={"mandateId": "pending-disable"},
                signing_options={},
                ui_context={
                    "kind": "intent",
                    "sessionId": "session-1",
                    "channelId": "web",
                },
                route=route,
            )
        )
    )
    await asyncio.sleep(0)

    cancelled = await a4p_runtime.disable_a4p_runtime()
    response = await task

    assert cancelled == 1
    assert response.approved is False
    assert response.rejectReason == "A4P was disabled while authorization was pending"
    assert a4p_runtime._runtime is None
    assert sent[-1]["payload"] == {
        "event_type": "a4p.authorization_terminated",
        "requestId": "pending-disable",
        "kind": "intent",
        "uiContext": {
            "kind": "intent",
            "sessionId": "session-1",
            "channelId": "web",
        },
        "reason": "A4P was disabled while authorization was pending",
        "code": "A4P_DISABLED",
    }
    late_response = await runtime.authorizer.request_authorization(
        WebAuthorizationRequest(
            request_id="late-request",
            mandate={"mandateId": "late-request"},
            signing_options={},
            ui_context={"sessionId": "session-1"},
            route=route,
        )
    )
    assert late_response.approved is False
    assert late_response.rejectReason == "A4P authorizer is disabled"


@pytest.mark.asyncio
async def test_reconfigure_server_preserves_issued_session_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = A4PRuntime(
        {"a4p": {"enabled": True, "server_id": "local://first"}}
    )
    runtime.store_intent_token(
        "session-1",
        {
            "tokenId": "token-1",
            "intent": {"actions": []},
            "expireAt": "2099-01-01T00:00:00Z",
        },
    )
    monkeypatch.setattr(a4p_runtime, "_runtime", runtime)
    route = _activate_execution_context()
    assert route is not None

    async def _send(*_args, **_kwargs) -> None:
        return None

    runtime.authorizer._send_push = _send
    pending_task = asyncio.create_task(
        runtime.authorizer.request_authorization(
            WebAuthorizationRequest(
                request_id="pending-reconfigure",
                mandate={"mandateId": "pending-reconfigure"},
                signing_options={},
                ui_context={"sessionId": "session-1"},
                route=route,
            )
        )
    )
    await asyncio.sleep(0)

    cancelled = await a4p_runtime.reconfigure_a4p_runtime(
        {"a4p": {"enabled": True, "server_id": "local://second"}}
    )
    pending_response = await pending_task
    replacement = a4p_runtime._runtime

    assert cancelled == 1
    assert pending_response.rejectReason == (
        "A4P configuration changed while authorization was pending"
    )
    assert replacement is not None
    assert replacement is not runtime
    assert replacement.config["server_id"] == "local://second"
    assert replacement.export_session_tokens()["session-1"][0]["tokenId"] == "token-1"


def test_agent_server_payload_preserves_agent_ref() -> None:
    from jiuwenswarm.server.agent_ws_server import _payload_to_request

    request = _payload_to_request(
        {
            "request_id": "request-1",
            "channel_id": "web",
            "session_id": "session-1",
            "req_method": "chat.send",
            "params": {"mode": "team"},
            "app_id": "app-1",
            "agent_ref": {"mode": "team", "id": "research"},
            "metadata": {"ws_id": "ws-1"},
        }
    )

    assert request.agent_ref == {"mode": "team", "id": "research"}
    assert request.metadata == {"ws_id": "ws-1", "app_id": "app-1"}


@pytest.mark.asyncio
async def test_a4p_cron_authorization_target_includes_job_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.cron import cron_runtime

    async def _get_job(cron_job_id: str, **kwargs):
        assert kwargs["user_id"] == "owner"
        return dict(
            id=cron_job_id, name="daily report",
            description="Write a daily report to the workspace", enabled=False,
            cron_expr="0 9 * * *", timezone="Asia/Shanghai",
        )

    monkeypatch.setattr(cron_runtime, "query_authoritative_cron_job", _get_job)
    target = await a4p_tools_module._resolve_cron_authorization_target(
        "cron-job-1", user_id="owner",
    )

    assert target is not None
    assert target["description"] == "Write a daily report to the workspace"


@pytest.mark.asyncio
@pytest.mark.parametrize("recursive", [True, False])
async def test_cron_file_scope_in_new_session_matches_only_the_submitted_pattern(monkeypatch, tmp_path, recursive):
    from openjiuwen.harness.tools.cron import CronToolContext

    from jiuwenswarm.agents.harness.common.tools.cron import cron_tools
    from jiuwenswarm.agents.harness.common.tools.cron.cron_runtime import CronRuntimeBridge
    from jiuwenswarm.common.runtime_workspace import bind_session_runtime_workspace

    root = tmp_path.resolve() / "tenant" / "projects"
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(root))
    monkeypatch.setenv("JIUWENSWARM_TASK_REGISTRY_DIR", str(tmp_path / "registry"))
    config = {"a4p": {"enabled": True}}
    runtime = A4PRuntime(config)
    metadata = {
        "user_id": "owner", "routing": {"group_id": "group", "bot_id": "bot"},
        "project_id": "another-project", "project_dir": str(tmp_path / "unrelated"),
    }
    _activate_execution_context(session_id="new-session", user_id="owner", metadata=metadata)
    stored = {
        "id": "daily", "name": "Report", "user_id": "owner", "enabled": False, "project_id": "default",
        "session_id": "creation-session", "description": "Write 11 to 1.txt",
    }
    queries = []
    displayed = []

    async def gateway(payload: dict) -> bool:
        body = payload["body"]
        assert payload["metadata"]["_jiuwenswarm_cron_owner_user_id"] == "owner"
        if body["action"] == "list":
            cron_tools.resolve_gateway_cron_command_ack(body["command_id"], {"data": [stored]})
            return True
        assert body["action"] == "get" and body["data"]["job_id"] == "daily"
        authoritative = bool(body["data"].get("authoritative"))
        if not authoritative:
            assert body["data"] == {"job_id": "daily", "group_id": "group", "bot_id": "bot"}
        queries.append((payload["session_id"], authoritative))
        data = {"status": "found", "job": stored} if authoritative else stored
        cron_tools.resolve_gateway_cron_command_ack(body["command_id"], {"data": data})
        return True

    async def approve(request: WebAuthorizationRequest) -> UserAuthorizationResponse:
        displayed.extend(action["params"] for action in request.original_actions)
        return UserAuthorizationResponse(approved=True, signedMandate=approve_user_mandate(request.mandate))

    monkeypatch.setattr(cron_tools, "send_runtime_push", gateway)
    monkeypatch.setattr(runtime.authorizer, "request_authorization", approve)
    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: config)
    monkeypatch.setattr(a4p_tools_module, "get_a4p_runtime", lambda: runtime)
    tools = CronRuntimeBridge().build_tools(
        context=CronToolContext(channel_id="web", session_id="new-session", metadata=metadata),
        agent_id="agent-1",
    )
    by_name = {tool.card.name: tool for tool in tools}
    jobs = await by_name["cron_list_jobs"].invoke({})
    target = next(item for item in jobs if item["name"] == "Report")
    assert target["enabled"] is False
    job = await by_name["cron_get_job"].invoke({"job_id": target["id"]})
    assert job["project_id"] == "default"
    assert "workspace" not in job
    assert "workspace" not in stored

    # Simulate the Agent's explicit choice. A bare filename must stay relative.
    pattern = str(root / "**" / "1.txt") if recursive else "1.txt"
    actions = [{"name": "write_file", "params": {"file_path": pattern}}]
    grant = await get_tools("new-session")[0].invoke({"actions": actions, "cronJobId": job["id"]})
    assert queries == [("new-session", False), ("new-session", True)]
    assert displayed == [{"file_path": pattern}]
    assert grant["permittedActions"] == actions

    reloaded = A4PRuntime(config)
    summary = await reloaded.cron_intent_authorization_summary("daily")
    assert summary["actions"][0]["params"]["file_path"] == pattern

    async def permitted(path: str | Path, job_id: str = "daily") -> bool:
        return await reloaded.find_valid_cron_intent_token(
            cron_job_id=job_id, identity=A4PIdentity(agent_id="agent-1"), action="write_file",
            params={"file_path": str(path), "content": "11"},
        ) is not None

    runs = [
        bind_session_runtime_workspace(
            internal_workspace_dir=tmp_path / "internal", project_dir=None, session_id=session_id,
        )
        for session_id in ("cron-run-1", "cron-run-2")
    ]
    assert runs[0].cwd != runs[1].cwd
    for run in runs:
        assert await permitted(run.cwd / "1.txt") is recursive
        assert await permitted(run.outputs_dir / "1.txt") is recursive
        assert not await permitted(run.cwd / "2.txt")
        assert not await permitted(run.cwd / "1.txt", "another-job")
    assert await permitted("1.txt") is not recursive
    assert not await permitted(tmp_path / "1.txt")


@pytest.mark.asyncio
async def test_a4p_tool_rejects_unknown_cron_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _missing_target(cron_job_id: str, **kwargs):
        _ = cron_job_id
        return None

    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    monkeypatch.setattr(a4p_tools_module, "_resolve_cron_authorization_target", _missing_target)
    _activate_execution_context()
    result = await request_a4p_intent_authorization(
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        cron_job_id="missing-job",
        _session_id="session-1",
    )

    assert result["ok"] is False
    assert result["code"] == "CRON_JOB_NOT_FOUND"


@pytest.mark.asyncio
async def test_a4p_tool_rejects_enabled_cron_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _enabled_target(cron_job_id: str, **kwargs):
        return {
            "type": "cronJob",
            "cronJobId": cron_job_id,
            "enabled": True,
        }

    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    monkeypatch.setattr(
        a4p_tools_module,
        "_resolve_cron_authorization_target",
        _enabled_target,
    )
    _activate_execution_context()
    result = await request_a4p_intent_authorization(
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        cron_job_id="enabled-job",
        _session_id="session-1",
    )

    assert result["ok"] is False
    assert result["code"] == "CRON_JOB_MUST_BE_DISABLED"


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_a4p_cron_authorization_success_requires_explicit_enable(
    monkeypatch: pytest.MonkeyPatch, partial: bool,
) -> None:
    async def _disabled_target(cron_job_id: str, **kwargs):
        return {
            "type": "cronJob",
            "cronJobId": cron_job_id,
            "enabled": False,
        }

    class _Runtime:
        async def request_intent_authorization(self, **kwargs):
            assert kwargs["cron_job_id"] == "disabled-job"
            return {
                "requestId": "request-1",
                "approved": True,
                "partial": partial,
                "intentToken": {
                    "tokenId": "token-1",
                    "subject": {"type": "agent", "id": "agent:agent-1"},
                    "intent": {"actions": kwargs["actions"][:1]},
                    "expireAt": "2099-01-01T00:00:00Z",
                },
            }

    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    monkeypatch.setattr(
        a4p_tools_module,
        "_resolve_cron_authorization_target",
        _disabled_target,
    )
    monkeypatch.setattr(a4p_tools_module, "get_a4p_runtime", lambda: _Runtime())
    _activate_execution_context()
    actions = [{"name": "bash", "params": {"command": "pwd"}}]
    if partial:
        actions.append({"name": "write_file", "params": {"file_path": "1.txt"}})
    result = await request_a4p_intent_authorization(
        actions=actions,
        cron_job_id="disabled-job",
        _session_id="session-1",
    )

    assert result["ok"] is True
    assert result["token"]["intent"]["actions"] == [
        {"name": "bash", "params": {"command": "pwd"}}
    ]
    assert result["cronJobEnabled"] is False
    if partial:
        assert result["unapprovedActions"] == actions[1:]
        assert "nextAction" not in result
        return
    assert result["nextAction"] == {
        "tool": "cron_toggle_job",
        "arguments": {"job_id": "disabled-job", "enabled": True},
    }


@pytest.mark.asyncio
async def test_a4p_intent_token_matches_session_action_and_identity(tmp_path) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    identity = A4PIdentity(agent_id="agent-1")

    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": identity.agent_id,
            "userId": INTERNAL_A4P_USER_ID,
            "intent": {"actions": _normalize_actions([
                {"name": "read_file", "params": {"file_path": str(tmp_path / "a.txt")}},
            ])},
            "validitySeconds": 60,
        }
    )
    signed = approve_user_mandate(prepared.mandate or {})
    completed = await runtime.server.complete_intent_authorization(
        {"signedMandate": signed}
    )
    assert completed.intentToken is not None
    runtime.store_intent_token("session-1", completed.intentToken)

    matched = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="read_file",
        params={"file_path": str(tmp_path / "a.txt")},
    )
    assert matched is not None

    mismatch = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="read_file",
        params={"file_path": str(tmp_path / "b.txt")},
    )
    assert mismatch is None

    wrong_agent = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=A4PIdentity(agent_id="agent-2"),
        action="read_file",
        params={"file_path": str(tmp_path / "a.txt")},
    )
    assert wrong_agent is None


@pytest.mark.asyncio
async def test_a4p_session_tokens_accumulate_across_authorization_stages() -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    identity = A4PIdentity(agent_id="agent-1")

    async def _issue_stage_token(command: str) -> dict[str, Any]:
        prepared = await runtime.server.prepare_intent_authorization(
            {
                "agentId": identity.agent_id,
                "userId": INTERNAL_A4P_USER_ID,
                "intent": {
                    "actions": _normalize_actions(
                        [{"name": "bash", "params": {"command": command}}]
                    )
                },
                "validitySeconds": 60,
            }
        )
        signed = approve_user_mandate(prepared.mandate or {})
        completed = await runtime.server.complete_intent_authorization(
            {"signedMandate": signed}
        )
        assert completed.intentToken is not None
        runtime.store_intent_token("session-1", completed.intentToken)
        return completed.intentToken

    first_command = "python scripts/discover_endpoint.py --json"
    second_command = "python scripts/configure.py --endpoint http://127.0.0.1:9333"
    first_token = await _issue_stage_token(first_command)
    second_token = await _issue_stage_token(second_command)

    stored = runtime.export_session_tokens()["session-1"]
    assert [token["tokenId"] for token in stored] == [
        first_token["tokenId"],
        second_token["tokenId"],
    ]
    assert await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={"command": first_command},
    ) is not None
    assert await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={"command": second_command},
    ) is not None
    assert await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={"command": "python scripts/unapproved.py"},
    ) is None


@pytest.mark.asyncio
async def test_a4p_intent_token_subset_glob_matches_write_file_content() -> None:
    """SDK glob support: path constraint "*.md" should match "零点之后.md".

    Locks in the a4p SDK update (commit 123a7959) that introduced
    `_param_value_matches` with fnmatch glob for string constraints.
    This mirrors the real JiuwenSwarm scenario where an Agent requests
    an intent token for write_file with a directory glob pattern.
    """
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    identity = A4PIdentity(agent_id="agent-1")

    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": identity.agent_id,
            "userId": INTERNAL_A4P_USER_ID,
            "intent": {
                "actions": _normalize_actions(
                    [
                        {
                            "name": "write_file",
                            "params": {
                                "file_path": "/Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说/*.md"
                            },
                        }
                    ]
                )
            },
            "validitySeconds": 60,
        }
    )
    signed = approve_user_mandate(prepared.mandate or {})
    completed = await runtime.server.complete_intent_authorization(
        {"signedMandate": signed}
    )
    assert completed.intentToken is not None
    runtime.store_intent_token("session-1", completed.intentToken)

    matched = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="write_file",
        params={
            "file_path": "/Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说/零点之后.md",
            "content": "# 《零点之后》\n\n正文...",
        },
    )
    assert matched is not None

    non_match = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="write_file",
        params={
            "file_path": "/Users/yukuan/.jiuwenswarm/agent/workspace/其他/xx.txt",
            "content": "",
        },
    )
    assert non_match is None


@pytest.mark.asyncio
async def test_a4p_intent_token_allow_extra_params_tolerates_unlisted_keys() -> None:
    """SDK allowExtraParams: bash call with `description` not in token constraint should pass.

    Locks in the a4p SDK update (commit db17f3d5) that introduced
    `allowExtraParams` on intent action specs. This mirrors the real
    JiuwenSwarm scenario where an Agent requests a bash intent token with
    only `command` constrained, and the actual bash call also carries
    `description` / `timeout` etc.
    """
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    identity = A4PIdentity(agent_id="agent-1")

    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": identity.agent_id,
            "userId": INTERNAL_A4P_USER_ID,
            "intent": {
                "actions": [
                    {
                        "name": "bash",
                        "params": {
                            "command": "mkdir -p /Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说"
                        },
                        "allowExtraParams": True,
                    }
                ]
            },
            "validitySeconds": 60,
        }
    )
    signed = approve_user_mandate(prepared.mandate or {})
    completed = await runtime.server.complete_intent_authorization(
        {"signedMandate": signed}
    )
    assert completed.intentToken is not None
    runtime.store_intent_token("session-1", completed.intentToken)

    matched = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={
            "command": "mkdir -p /Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说",
            "description": "创建科幻小说目录",
            "timeout": 30,
        },
    )
    assert matched is not None

    redundantly_quoted_path = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={
            "command": (
                'mkdir -p "/Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说"'
            ),
            "description": "创建科幻小说目录",
        },
    )
    assert redundantly_quoted_path is not None

    appended_command = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={
            "command": (
                "mkdir -p /Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说 "
                "&& ls -la /Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说"
            ),
            "description": "创建科幻小说目录",
        },
    )
    assert appended_command is None

    quoted_glob = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={
            "command": 'mkdir -p "/Users/yukuan/.jiuwenswarm/agent/workspace/科幻*"',
        },
    )
    assert quoted_glob is None

    wrong_command = await runtime.find_valid_intent_token(
        session_id="session-1",
        identity=identity,
        action="bash",
        params={
            "command": "rm -rf /",
            "description": "",
        },
    )
    assert wrong_command is None


@pytest.mark.asyncio
async def test_a4p_verification_does_not_rewrite_signed_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    token = {
        "tokenId": "signed-token",
        "intent": {
            "actions": [
                {
                    "name": "bash",
                    "params": {"command": 'mkdir -p "/tmp/a4p"'},
                    "allowExtraParams": True,
                }
            ]
        },
        "signature": "signed-over-the-original-scope",
    }
    captured: dict[str, Any] = {}

    async def _verify(request: dict[str, Any]) -> SimpleNamespace:
        captured.update(request)
        return SimpleNamespace(valid=True)

    monkeypatch.setattr(runtime.server, "verify_intent_token", _verify)

    valid = await runtime._verify_intent_token(
        token=token,
        identity=A4PIdentity(agent_id="agent-1"),
        action="bash",
        params={"command": 'mkdir -p "/tmp/a4p"'},
    )

    assert valid is True
    assert captured["token"] is token
    assert captured["token"]["intent"]["actions"][0]["params"]["command"] == (
        'mkdir -p "/tmp/a4p"'
    )
    assert captured["expected"]["params"]["command"] == "mkdir -p /tmp/a4p"


@pytest.mark.asyncio
async def test_a4p_cron_intent_token_persists_and_matches_job(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(a4p_runtime, "get_config_dir", lambda: tmp_path)
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    identity = A4PIdentity(agent_id="agent-1")

    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": identity.agent_id,
            "userId": INTERNAL_A4P_USER_ID,
            "intent": {"actions": [{"name": "bash", "params": {"command": "pwd"}}]},
            "validitySeconds": 60,
        }
    )
    signed = approve_user_mandate(prepared.mandate or {})
    completed = await runtime.server.complete_intent_authorization(
        {"signedMandate": signed}
    )
    assert completed.intentToken is not None

    await runtime.store_cron_intent_token("cron-job-1", completed.intentToken)

    store_path = tmp_path / "a4p" / CRON_INTENT_TOKENS_DB_FILENAME
    with closing(sqlite3.connect(store_path)) as connection:
        persisted = connection.execute(
            "SELECT token_json FROM cron_intent_tokens WHERE cron_job_id = ?",
            ("cron-job-1",),
        ).fetchone()
    assert persisted is not None
    assert json.loads(persisted[0])["tokenId"] == completed.intentToken["tokenId"]

    reloaded = A4PRuntime({"a4p": {"enabled": True}})
    matched = await reloaded.find_valid_cron_intent_token(
        cron_job_id="cron-job-1",
        identity=identity,
        action="bash",
        params={"command": "pwd"},
    )
    assert matched is not None

    missing_job = await reloaded.find_valid_cron_intent_token(
        cron_job_id="cron-job-2",
        identity=identity,
        action="bash",
        params={"command": "pwd"},
    )
    assert missing_job is None

    wrong_params = await reloaded.find_valid_cron_intent_token(
        cron_job_id="cron-job-1",
        identity=identity,
        action="bash",
        params={"command": "ls"},
    )
    assert wrong_params is None


@pytest.mark.asyncio
async def test_a4p_cron_token_allows_repeated_checks_across_restart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(a4p_runtime, "get_config_dir", lambda: tmp_path)
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    identity = A4PIdentity(agent_id="agent-1")
    prepared = await runtime.server.prepare_intent_authorization(
        {
            "agentId": identity.agent_id,
            "userId": INTERNAL_A4P_USER_ID,
            "intent": {"actions": [{"name": "bash", "params": {"command": "pwd"}}]},
            "validitySeconds": 60,
        }
    )
    signed = approve_user_mandate(prepared.mandate or {})
    completed = await runtime.server.complete_intent_authorization(
        {"signedMandate": signed}
    )
    assert completed.intentToken is not None
    await runtime.store_cron_intent_token("cron-job-1", completed.intentToken)

    first = await runtime.find_valid_cron_intent_token(
        cron_job_id="cron-job-1",
        identity=identity,
        action="bash",
        params={"command": "pwd"},
    )
    assert first is not None
    second = await runtime.find_valid_cron_intent_token(
        cron_job_id="cron-job-1",
        identity=identity,
        action="bash",
        params={"command": "pwd"},
    )
    assert second is not None

    reloaded = A4PRuntime({"a4p": {"enabled": True}})
    after_restart = await reloaded.find_valid_cron_intent_token(
        cron_job_id="cron-job-1",
        identity=identity,
        action="bash",
        params={"command": "pwd"},
    )
    assert after_restart is not None
    assert sorted(path.name for path in (tmp_path / "a4p").iterdir()) == [
        CRON_INTENT_TOKENS_DB_FILENAME
    ]


@pytest.mark.asyncio
async def test_a4p_cron_authorization_summary_exposes_scope_without_token(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(a4p_runtime, "get_config_dir", lambda: tmp_path)
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    token = {
        "tokenId": "token-secret-value",
        "subject": {"type": "agent", "id": "agent:agent-1"},
        "intent": {
            "actions": [
                {
                    "name": "write_file",
                    "params": {"file_path": "/workspace/reports/*.md"},
                    "allowExtraParams": True,
                }
            ],
        },
        "expireAt": "2099-01-01T00:00:00Z",
    }
    await runtime.store_cron_intent_token("job-1", token)

    summary = await runtime.cron_intent_authorization_summary("job-1")

    assert summary == {
        "cronJobId": "job-1",
        "tokenId": "token-secret",
        "actions": token["intent"]["actions"],
        "expireAt": "2099-01-01T00:00:00Z",
    }
    assert "token" not in summary


def test_a4p_cron_token_store_preserves_cross_instance_updates(tmp_path) -> None:
    path = tmp_path / "a4p" / CRON_INTENT_TOKENS_DB_FILENAME
    first = SQLiteCronIntentTokenStore(path)
    second = SQLiteCronIntentTokenStore(path)
    first.put(
        "job-1",
        {"tokenId": "token-1", "expireAt": "2099-01-01T00:00:00Z"},
    )
    second.put(
        "job-2",
        {"tokenId": "token-2", "expireAt": "2099-01-01T00:00:00Z"},
    )
    replacement = {"tokenId": "replacement", "expireAt": "2099-01-01T00:00:00Z"}
    first.put("job-1", replacement)

    assert second.get("job-1") == replacement
    assert second.get("job-2") == {
        "tokenId": "token-2",
        "expireAt": "2099-01-01T00:00:00Z",
    }


def test_a4p_cron_token_stale_cleanup_does_not_delete_concurrent_update(
    tmp_path,
) -> None:
    store = SQLiteCronIntentTokenStore(
        tmp_path / "a4p" / CRON_INTENT_TOKENS_DB_FILENAME
    )
    old = {"tokenId": "old", "expireAt": "2000-01-01T00:00:00Z"}
    new = {"tokenId": "new", "expireAt": "2099-01-01T00:00:00Z"}
    store.put("job-1", old)
    store.put("job-1", new)

    store._remove_if_unchanged(
        "job-1",
        json.dumps(old, ensure_ascii=False, separators=(",", ":")),
    )

    assert store.get("job-1") == new


def test_a4p_normalize_actions_uses_internal_subset_semantics() -> None:
    actions = [
        {
            "name": "bash",
            "params": {
                "command": "mkdir -p /Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说",
                "allowExtraParams": True,
            },
        }
    ]
    normalized = _normalize_actions(actions)
    assert normalized == [
        {
            "name": "bash",
            "params": {"command": "mkdir -p /Users/yukuan/.jiuwenswarm/agent/workspace/科幻小说"},
            "allowExtraParams": True,
        }
    ]

    # Obsolete input at either level is ignored; the internal SDK value is true.
    actions_mixed = [
        {
            "name": "bash",
            "params": {"command": "ls", "allowExtraParams": "ignored"},
            "allowExtraParams": False,
        }
    ]
    normalized_mixed = _normalize_actions(actions_mixed)
    assert normalized_mixed == [
        {
            "name": "bash",
            "params": {"command": "ls"},
            "allowExtraParams": True,
        }
    ]
    assert "allowExtraParams" not in normalized_mixed[0]["params"]


@pytest.mark.parametrize(
    "action",
    [
        {"name": "bash", "params": {"command": "pwd"}},
        {"name": "mcp_exec_command", "params": {"command": "pwd"}},
        {"name": "create_terminal", "params": {"cmd": "python"}},
        {"name": "write_file", "params": {"file_path": "/workspace/a.txt"}},
        {"name": "edit_file", "params": {"file_path": "/workspace/a.txt"}},
        {"name": "acp_chat", "params": {"agent": "reviewer"}},
    ],
)
def test_a4p_action_scope_policy_accepts_registered_tools(action) -> None:
    assert _normalize_actions([action]) == [
        {
            **action,
            "allowExtraParams": True,
        }
    ]


@pytest.mark.parametrize(
    ("actions", "code", "action_index", "action_name", "required_fields"),
    [
        ([], "A4P_ACTION_SCOPE_INVALID", None, None, []),
        ([{"name": "bash", "params": {}}], "A4P_ACTION_SCOPE_INVALID", 0, "bash", ["command"]),
        (
            [{"name": "bash", "params": {"description": "list files"}}],
            "A4P_ACTION_SCOPE_INVALID",
            0,
            "bash",
            ["command"],
        ),
        ([{"name": "bash", "params": "*"}], "A4P_ACTION_SCOPE_INVALID", 0, "bash", ["command"]),
        (
            [{"name": "write_file", "params": {"path": "/workspace/a.txt"}}],
            "A4P_ACTION_SCOPE_INVALID",
            0,
            "write_file",
            ["file_path"],
        ),
        (
            [{"name": "write_file", "params": {"file_path": "/workspace/stories/"}}],
            "A4P_ACTION_SCOPE_INVALID",
            0,
            "write_file",
            ["file_path"],
        ),
        (
            [{"name": "write_file", "params": {"file_path": "/workspace/*/story.md"}}],
            "A4P_ACTION_SCOPE_INVALID",
            0,
            "write_file",
            ["file_path"],
        ),
        (
            [{"name": "write_file", "params": {"file_path": "*.md"}}],
            "A4P_ACTION_SCOPE_INVALID",
            0,
            "write_file",
            ["file_path"],
        ),
        (
            [{"name": "unknown_tool", "params": {"target": "x"}}],
            "A4P_ACTION_SCOPE_UNSUPPORTED",
            0,
            "unknown_tool",
            [],
        ),
        (
            [{"name": "write", "params": {"path": "/workspace/a.txt"}}],
            "A4P_ACTION_SCOPE_UNSUPPORTED",
            0,
            "write",
            [],
        ),
        (
            [{"name": "search_replace", "params": {"file_path": "/workspace/a.txt"}}],
            "A4P_ACTION_SCOPE_UNSUPPORTED",
            0,
            "search_replace",
            [],
        ),
    ],
)
@pytest.mark.asyncio
async def test_a4p_tool_rejects_invalid_scope_before_runtime(
    monkeypatch: pytest.MonkeyPatch,
    actions,
    code,
    action_index,
    action_name,
    required_fields,
) -> None:
    class _Runtime:
        async def request_intent_authorization(self, **kwargs):
            raise AssertionError("invalid scope must not reach the A4P runtime")

    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    monkeypatch.setattr(a4p_tools_module, "get_a4p_runtime", lambda: _Runtime())
    _activate_execution_context()
    result = await request_a4p_intent_authorization(
        actions=actions,
        _session_id="session-1",
    )

    assert result == {
        "ok": False,
        "error": result["error"],
        "code": code,
        "actionIndex": action_index,
        "actionName": action_name,
        "requiredScopeFields": required_fields,
    }


@pytest.mark.asyncio
async def test_a4p_authorization_push_uses_session_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    route = _activate_execution_context()
    sent: list[dict] = []

    class _Server:
        async def send_push(self, msg: dict) -> None:
            sent.append(msg)

    class _AgentWebSocketServer:
        @staticmethod
        def get_instance() -> _Server:
            return _Server()

    from jiuwenswarm.common import host_services
    monkeypatch.setattr(host_services, "_runtime_push_handler", _Server().send_push)
    assert route is not None
    await runtime.authorizer._send_push(
        WebAuthorizationRequest(
            request_id="req-1",
            mandate={
                "type": "a4p/v1/intent-mandate",
                "mandateId": "req-1",
                "intent": {
                    "actions": [
                        {"name": "bash", "params": {"command": "pwd"}},
                    ]
                },
            },
            signing_options={"signatureMethod": "test"},
            ui_context={"kind": "intent", "sessionId": "session-1", "channelId": "web"},
            route=route,
        ),
        event_type="a4p.authorization_request",
    )

    assert sent[0]["channel_id"] == "web"
    assert sent[0]["session_id"] == "session-1"
    assert sent[0]["payload"]["event_type"] == "a4p.authorization_request"
    assert sent[0]["payload"]["requestId"] == "req-1"
    assert sent[0]["payload"]["mandate"]["type"] == "a4p/v1/intent-mandate"
    assert sent[0]["payload"]["mandate"]["mandateId"] == "req-1"
    assert sent[0]["payload"]["signingOptions"] == {"signatureMethod": "test"}


@pytest.mark.asyncio
@pytest.mark.parametrize("cron", [False, True])
async def test_recursive_grant_partial_approval_and_reuse(monkeypatch, tmp_path, cron):
    config = {"a4p": {"enabled": True}}
    runtime = A4PRuntime(config)
    route = _activate_execution_context()
    requests = asyncio.Queue()

    async def send(request, *, event_type, terminal=None):
        if terminal is None:
            await requests.put(request)

    async def cron_target(job_id, *, user_id, request_id, session_id):
        return {"cronJobId": job_id, "enabled": False}

    async def ask(session_id, action):
        return "ask"

    monkeypatch.setattr(runtime.authorizer, "_send_push", send)
    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: config)
    monkeypatch.setattr(a4p_tools_module, "get_a4p_runtime", lambda: runtime)
    monkeypatch.setattr(a4p_tools_module, "_resolve_cron_authorization_target", cron_target)
    monkeypatch.setattr(a4p_tools_module, "evaluate_action", ask)
    pattern = str(tmp_path.resolve() / "**" / "*.md")
    actions = [
        {"name": name, "params": {"file_path": pattern}}
        for name in ("write_file", "edit_file")
    ]
    tool = get_tools("session-1")[0]
    arguments = {"actions": actions}
    if cron:
        arguments["cronJobId"] = "recursive-job"
    task = asyncio.create_task(tool.invoke(arguments))
    initial = await asyncio.wait_for(requests.get(), 2)
    assert [a["params"]["file_path"] for a in initial.original_actions] == [pattern, pattern]
    assert (await runtime.authorizer.reprepare(initial.request_id, route, [1]))["ok"]
    replacement = await asyncio.wait_for(requests.get(), 2)
    assert replacement.original_actions == initial.original_actions
    assert runtime.authorizer.complete(replacement.request_id, route)["ok"]
    result = await asyncio.wait_for(task, 2)
    assert result["partial"]
    assert result["permittedActions"] == actions[1:]
    assert result["unapprovedActions"] == actions[:1]
    assert result["token"]["intent"]["actions"] == actions[1:]

    target = {"file_path": str(tmp_path / "nested" / "note.md")}
    identity = A4PIdentity(agent_id="agent-1")
    if cron:
        reloaded = A4PRuntime(config)
        summary = await reloaded.cron_intent_authorization_summary("recursive-job")
        assert summary["actions"][0]["params"]["file_path"] == pattern
        assert await reloaded.find_valid_cron_intent_token(
            cron_job_id="recursive-job", identity=identity, action="edit_file", params=target,
        )
        assert await reloaded.find_valid_cron_intent_token(
            cron_job_id="recursive-job", identity=identity, action="write_file", params=target,
        ) is None
    else:
        concrete = [{"name": "edit_file", "params": target}]
        reused = await asyncio.wait_for(tool.invoke({"actions": concrete}), 2)
        assert reused["permittedActions"] == concrete
        assert not reused["authorizationRequired"]
        assert requests.empty()
        assert await runtime.find_valid_intent_token(
            session_id="session-1", identity=identity, action="write_file", params=target,
        ) is None


async def _start_partial_authorization(monkeypatch, *, cron=False, timeout=300):
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    runtime.authorizer.timeout_seconds = timeout
    route = _activate_execution_context()
    actions = [{"name": "bash", "params": {"command": cmd}} for cmd in ("pwd", "ls", "date")]
    pushes = asyncio.Queue()

    async def send(request, *, event_type, terminal=None):
        await pushes.put((request, event_type, terminal))

    monkeypatch.setattr(runtime.authorizer, "_send_push", send)
    task = asyncio.create_task(runtime.request_intent_authorization(
        session_id="session-1", channel_id="web", authorizer_route=route,
        identity=A4PIdentity(agent_id="agent-1"), actions=actions,
        cron_job_id="cron-partial" if cron else None,
        cron_authorization_target={"cronJobId": "cron-partial", "description": "test"} if cron else None,
        validity_seconds=60, reason="partial test",
    ))
    initial, _, _ = await asyncio.wait_for(pushes.get(), 2)
    return runtime, route, actions, pushes, task, initial


@pytest.mark.asyncio
@pytest.mark.parametrize("final_indexes", [[0, 1], [0, 1, 2], [0, 2]])
@pytest.mark.parametrize("cron", [False, True])
async def test_a4p_partial_round_trip(monkeypatch, final_indexes, cron):
    runtime, route, actions, pushes, task, initial = await _start_partial_authorization(monkeypatch, cron=cron)
    first = await runtime.authorizer.reprepare(initial.request_id, route, [1, 0])
    assert first["ok"]
    ab, _, _ = await asyncio.wait_for(pushes.get(), 2)
    assert ab.original_actions == actions
    assert ab.prepared_action_indexes == [0, 1]
    assert ab.mandate["intent"]["actions"] == [{**a, "allowExtraParams": False} for a in actions[:2]]
    assert ab.replaces_request_id == initial.request_id
    assert not runtime.authorizer.complete(initial.request_id, route)["ok"]
    assert not (await runtime.authorizer.reprepare(initial.request_id, route, [0]))["ok"]
    assert runtime.authorizer.pending_for_route(route)["pending"]["originalActions"] == actions
    same = await runtime.authorizer.reprepare(ab.request_id, route, [1, 0])
    assert same["pending"]["requestId"] == ab.request_id
    assert pushes.empty()
    current = ab
    if final_indexes != [0, 1]:
        assert (await runtime.authorizer.reprepare(ab.request_id, route, final_indexes))["ok"]
        current, _, _ = await asyncio.wait_for(pushes.get(), 2)
        assert not runtime.authorizer.complete(ab.request_id, route)["ok"]
    assert current.ui_context == initial.ui_context
    assert current.original_actions == actions
    assert runtime.authorizer.complete(current.request_id, route)["ok"]
    result = await asyncio.wait_for(task, 2)
    expected = [actions[i] for i in final_indexes]
    assert result["approved"]
    assert result["partial"] is (len(final_indexes) < 3)
    assert result["authorizedActions"] == expected
    assert result["unselectedActions"] == [a for i, a in enumerate(actions) if i not in final_indexes]
    assert result["intentToken"]["intent"]["actions"] == [{**a, "allowExtraParams": False} for a in expected]
    assert result["requestId"] == current.request_id
    assert runtime.authorizer.pending_for_route(route)["pending"] is None
    verifier = A4PRuntime({"a4p": {"enabled": True}}) if cron else runtime
    for index, action in enumerate(actions):
        kwargs = dict(identity=A4PIdentity(agent_id="agent-1"), action=action["name"], params=action["params"])
        token = (await verifier.find_valid_cron_intent_token(cron_job_id="cron-partial", **kwargs)
                 if cron else await verifier.find_valid_intent_token(session_id="session-1", **kwargs))
        assert (token is not None) is (index in final_indexes)


@pytest.mark.asyncio
async def test_a4p_partial_rejects_invalid_selection_and_route(monkeypatch):
    runtime, route, actions, pushes, task, initial = await _start_partial_authorization(monkeypatch)
    for indexes in (None, [], [True], [0, 0], [-1], [3], ["0"], [[0]], {"0": True}):
        result = await runtime.authorizer.reprepare(initial.request_id, route, indexes)
        assert result["code"] == "A4P_INVALID_SELECTION"
    other = AuthorizerRoute(session_id="other", app_id="default", agent_ref_mode="agent", agent_ref_id="agent-1")
    assert "route mismatch" in (await runtime.authorizer.reprepare(initial.request_id, other, [0]))["error"]
    snapshot = runtime.authorizer.pending_for_route(route)["pending"]
    snapshot["originalActions"][0]["params"]["command"] = "tampered"
    assert runtime.authorizer.pending_for_route(route)["pending"]["originalActions"] == actions
    assert pushes.empty()
    assert runtime.authorizer.reject(initial.request_id, route)["ok"]
    assert not (await asyncio.wait_for(task, 2))["approved"]


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["failure", "timeout", "disable", "cancel", "success"])
async def test_a4p_partial_reprepare_races_fail_closed(monkeypatch, end):
    runtime, route, _, pushes, task, initial = await _start_partial_authorization(
        monkeypatch, timeout=0.05 if end == "timeout" else 300,
    )
    entered, release = asyncio.Event(), asyncio.Event()
    prepare = runtime.server.prepare_intent_authorization

    async def blocked(payload):
        entered.set()
        await release.wait()
        if end == "failure":
            raise ValueError("test prepare failure")
        return await prepare(payload)

    monkeypatch.setattr(runtime.server, "prepare_intent_authorization", blocked)
    modification = asyncio.create_task(runtime.authorizer.reprepare(initial.request_id, route, [0]))
    await asyncio.wait_for(entered.wait(), 2)
    assert runtime.authorizer.pending_for_route(route)["pending"]["repreparing"]
    assert not runtime.authorizer.complete(initial.request_id, route)["ok"]
    assert not (await runtime.authorizer.reprepare(initial.request_id, route, [1]))["ok"]
    if end == "disable":
        await runtime.authorizer.cancel_all(reason="disabled", code="A4P_DISABLED")
    elif end == "timeout":
        assert not (await asyncio.wait_for(task, 2))["approved"]
    elif end == "cancel":
        modification.cancel()
    release.set()
    if end == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await modification
    else:
        result = await asyncio.wait_for(modification, 2)
        assert result["ok"] is (end == "success")
    if end == "success":
        current = runtime.authorizer.pending_for_route(route)["pending"]
        runtime.authorizer.complete(current["requestId"], route)
    result = await asyncio.wait_for(task, 2)
    assert result["approved"] is (end == "success")
    assert runtime.authorizer.pending_for_route(route)["pending"] is None
    assert not runtime.authorizer.complete(initial.request_id, route)["ok"]


@pytest.mark.asyncio
async def test_a4p_partial_approval_bound_to_latest_mandate(monkeypatch):
    runtime, route, _, pushes, task, initial = await _start_partial_authorization(monkeypatch)
    await runtime.authorizer.reprepare(initial.request_id, route, [0, 1])
    current, _, _ = await asyncio.wait_for(pushes.get(), 2)
    assert not runtime.authorizer.complete(initial.request_id, route)["ok"]
    assert not task.done()
    assert runtime.authorizer.complete(current.request_id, route)["ok"]
    assert (await asyncio.wait_for(task, 2))["approved"]


@pytest.mark.asyncio
async def test_a4p_partial_rpc_reprepare_and_unknown_fields(monkeypatch):
    runtime, route, _, _, task, initial = await _start_partial_authorization(monkeypatch)
    monkeypatch.setattr(a4p_rpc, "is_a4p_enabled", lambda *args, **kwargs: True)
    monkeypatch.setattr(a4p_rpc, "get_a4p_runtime", lambda: runtime)

    def rpc(params):
        return AgentRequest(
            request_id="rpc-partial", channel_id="web", session_id="session-1",
            req_method=ReqMethod.A4P_AUTHORIZATION_REPREPARE,
            params={"requestId": initial.request_id, "selectedActionIndexes": [0, 2], **params},
            metadata={"app_id": "default", "ws_id": "reconnected", "agent_ref": {"mode": "agent", "id": "agent-1"}},
        )

    invalid = await a4p_rpc.dispatch_a4p_request(rpc({"actions": [{"name": "bash"}]}))
    assert not invalid.ok
    assert invalid.payload["code"] == "BAD_REQUEST"
    result = await a4p_rpc.dispatch_a4p_request(rpc({}))
    assert result.ok
    current = result.payload["pending"]
    assert current["preparedActionIndexes"] == [0, 2]
    assert current["replacesRequestId"] == initial.request_id
    assert ReqMethod.A4P_AUTHORIZATION_REPREPARE in a4p_rpc.get_a4p_req_methods()
    runtime.authorizer.reject(current["requestId"], route)
    assert not (await asyncio.wait_for(task, 2))["approved"]


@pytest.mark.asyncio
async def test_a4p_partial_delivery_failure_closes_old_and_new_cards(monkeypatch):
    runtime, route, _, _, task, initial = await _start_partial_authorization(monkeypatch)
    terminated = []

    async def fail_push(request, *, event_type, terminal=None):
        if event_type == "a4p.authorization_request":
            raise RuntimeError("delivery failed")
        terminated.append(request.request_id)

    monkeypatch.setattr(runtime.authorizer, "_send_push", fail_push)
    result = await runtime.authorizer.reprepare(initial.request_id, route, [0])
    assert result["code"] == "A4P_REPREPARE_FAILED"
    assert initial.request_id in terminated
    assert len(terminated) == 2
    assert not (await asyncio.wait_for(task, 2))["approved"]
    assert runtime.authorizer.pending_for_route(route)["pending"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("replaces", [None, "previous-mandate"])
async def test_a4p_terminal_push_only_includes_existing_predecessor(monkeypatch, replaces):
    from jiuwenswarm.common import host_services

    sent = []

    async def send(payload):
        sent.append(payload)

    monkeypatch.setattr(host_services, "_runtime_push_handler", send)
    broker = WebAuthorizerBroker()
    request = WebAuthorizationRequest(
        request_id="current", mandate={}, signing_options={},
        ui_context={"sessionId": "session-1", "channelId": "web"},
        route=_activate_execution_context(), replaces_request_id=replaces,
    )
    await broker._send_terminal_push(request, reason="timeout", code="A4P_AUTHORIZATION_TIMEOUT")
    payload = sent[0]["payload"]
    if replaces:
        assert payload["replacesRequestId"] == replaces
    else:
        assert "replacesRequestId" not in payload


@pytest.mark.asyncio
async def test_a4p_initial_mandate_tampering_is_rejected_before_push(monkeypatch):
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    prepare = runtime.server.prepare_intent_authorization

    async def tampered_prepare(payload):
        result = await prepare(payload)
        result.mandate["intent"]["actions"][0]["params"]["command"] = "tampered"
        return result

    async def unexpected_push(*args, **kwargs):
        pytest.fail("unverified mandate must not reach the browser")

    monkeypatch.setattr(runtime.server, "prepare_intent_authorization", tampered_prepare)
    monkeypatch.setattr(runtime.authorizer, "_send_push", unexpected_push)
    result = await runtime.request_intent_authorization(
        session_id="session-1", channel_id="web", identity=A4PIdentity(agent_id="agent-1"),
        actions=[{"name": "bash", "params": {"command": "pwd"}}],
        authorizer_route=_activate_execution_context(),
    )
    assert result["approved"] is False
    assert result["verificationResult"]["valid"] is False


@pytest.mark.asyncio
async def test_a4p_reprepared_mandate_tampering_ends_authorization(monkeypatch):
    runtime, route, _, pushes, task, initial = await _start_partial_authorization(monkeypatch)
    prepare = runtime.server.prepare_intent_authorization

    async def tampered_prepare(payload):
        result = await prepare(payload)
        result.mandate["intent"]["actions"][0]["params"]["command"] = "tampered"
        return result

    monkeypatch.setattr(runtime.server, "prepare_intent_authorization", tampered_prepare)
    result = await runtime.authorizer.reprepare(initial.request_id, route, [0])
    assert not result["ok"]
    assert not (await asyncio.wait_for(task, 2))["approved"]
    assert runtime.authorizer.pending_for_route(route)["pending"] is None
    assert not runtime.authorizer.complete(initial.request_id, route)["ok"]


@pytest.mark.asyncio
async def test_a4p_request_rejects_an_untrusted_server():
    runtime = A4PRuntime({"a4p": {"enabled": True}})
    other = A4PRuntime({"a4p": {"enabled": True, "server_id": "local://untrusted"}})
    prepared = await other.server.prepare_intent_authorization({
        "agentId": "agent-1", "userId": INTERNAL_A4P_USER_ID,
        "intent": {"actions": [{"name": "bash", "params": {"command": "pwd"}}]},
    })
    with pytest.raises(ValueError):
        runtime._verify_authorization_request(
            mandate=prepared.mandate, signing_options=dict(prepared.signingOptions or {}),
        )


def test_a4p_registered_methods_contain_only_config_and_authorization():
    assert {method.value for method in a4p_rpc.get_a4p_req_methods()} == {
        "a4p.config.get", "a4p.config.update", "a4p.authorization.complete",
        "a4p.authorization.pending", "a4p.authorization.reject", "a4p.authorization.reprepare",
    }


def test_a4p_legacy_signature_config_is_kept_but_server_stays_unsigned(tmp_path):
    credential_path = tmp_path / "a4p" / "webauthn_credentials.json"
    credential_path.parent.mkdir()
    credential_path.write_text("existing credentials")
    runtime = A4PRuntime({"a4p": {"enabled": True, "require_user_signature": True}})
    assert runtime.config == {"enabled": True, "require_user_signature": True}
    assert not runtime.server.require_user_signature
    assert credential_path.read_text() == "existing credentials"


def test_web_cron_authorizer_is_request_scoped() -> None:
    request = SimpleNamespace(
        request_id="cron-run", session_id="same-session", channel_id="web",
        req_method=ReqMethod.CHAT_SEND, params={},
        metadata={"cron": {"job_id": "job-1"}, "ws_id": "connected-browser"},
    )
    cron = build_authorization_execution_context(request, agent_id="main", mode="agent")
    assert cron.is_cron_execution
    assert cron.authorizer_route is None
    assert not cron.is_interactive_web
    request.request_id = "user-follow-up"
    request.metadata = {"ws_id": "connected-browser"}
    follow_up = build_authorization_execution_context(request, agent_id="main", mode="agent")
    assert not follow_up.is_cron_execution
    assert follow_up.authorizer_route is not None
    assert follow_up.is_interactive_web


@pytest.mark.asyncio
async def test_web_cron_cannot_request_authorization_even_with_stale_route(monkeypatch):
    monkeypatch.setattr(a4p_tools_module, "get_config", lambda: {"a4p": {"enabled": True}})
    monkeypatch.setattr(
        a4p_tools_module, "get_a4p_runtime",
        lambda: pytest.fail("cron must not reach the interactive authorization runtime"),
    )
    _activate_execution_context(session_id="cron-guard", metadata={"cron": {"job_id": "job-1"}})
    try:
        context = AUTHORIZATION_EXECUTION_CONTEXTS.get("cron-guard")
        assert context.authorizer_route is not None
        assert not context.is_interactive_web
        result = await request_a4p_intent_authorization(
            actions=[{"name": "bash", "params": {"command": "echo cron"}}],
            _session_id="cron-guard",
        )
        assert result["code"] == "A4P_CRON_AUTHORIZATION_UNAVAILABLE"
    finally:
        AUTHORIZATION_EXECUTION_CONTEXTS.clear()
