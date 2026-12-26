# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise Host-owned Team reviewer context without granting permissions."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    RootDecisionContext, RootIntentTurn, RootIntentTurnKind,
)
from jiuwenswarm.agents.harness.team.rails import team_smart_permission_rail as module


def _reviewer_call(monkeypatch, args, *, name="send_message", turns=()):
    class MessageTool:
        pass

    monkeypatch.setattr(module, "SendMessageTool", MessageTool)
    backend = SimpleNamespace(message_manager=object())
    tool = MessageTool()
    tool._team = backend
    tool.message_manager = backend.message_manager
    context = RootDecisionContext("root", "current", "web", turns)
    agent = SimpleNamespace(react_agent=object())
    scope = SimpleNamespace(
        verified=True, agent=agent, member_name="qa", role="teammate", backend=backend,
        check_binding=Mock(), freeze=Mock(),
        session=SimpleNamespace(context=context, members={
            "qa": SimpleNamespace(member_name="qa"), "frontend": SimpleNamespace(member_name="frontend"),
        }),
    )
    evaluator = object.__new__(module._TeamPolicyEvaluator)
    evaluator.scope = scope
    scope.group = SimpleNamespace(permission_rail=SimpleNamespace(policy_evaluator=evaluator))
    ctx = SimpleNamespace(agent=agent.react_agent, inputs=SimpleNamespace(
        tool_name=name, tool_call=SimpleNamespace(name=name, arguments=args),
    ))
    setattr(ctx, module._BINDING, {"target": (object(), tool), "revision": 1})
    base = SimpleNamespace(scope=scope, parse_tool_args=lambda call: call.arguments)
    return base, ctx, tool


def _project(base, ctx):
    token = module._CURRENT_CALL.set((base.scope, ctx))
    try:
        return module._TeamPermissionBase.reviewer_team_context(base, ctx)
    finally:
        module._CURRENT_CALL.reset(token)


@pytest.mark.parametrize(("args", "expected"), [
    ({"to": "user"}, {"kind": "current_team_user"}),
    ({"targets": ["user"]}, {"kind": "current_team_user"}),
    ({"to": "frontend"}, {"kind": "named_team_member", "targets": ["frontend"]}),
    ({"to": "user", "targets": ["frontend"]}, {"kind": "unresolved"}),
    ({"targets": ["user", "frontend"]}, {"kind": "unresolved"}),
    ({"to": "other-session"}, {"kind": "unresolved"}),
    ({"to": "*"}, {"kind": "unresolved"}),
])
def test_reviewer_recipient_requires_single_consistent_bound_target(monkeypatch, args, expected):
    base, ctx, _tool = _reviewer_call(monkeypatch, args)
    evidence = _project(base, ctx)
    assert evidence["execution_member"] == {"name": "qa", "role": "teammate"}
    assert evidence["recipient"] == expected
    base.scope.check_binding.assert_called_once_with(getattr(ctx, module._BINDING), "send_message")
    base.scope.freeze.assert_called_once_with(ctx, "send_message", args)


@pytest.mark.parametrize("fault", ["subclass", "foreign_team", "foreign_manager", "foreign_evaluator"])
def test_reviewer_context_does_not_certify_replaced_message_binding(monkeypatch, fault):
    base, ctx, tool = _reviewer_call(monkeypatch, {"to": "user"})
    if fault == "subclass":
        class Replacement(type(tool)):
            pass

        replacement = Replacement()
        replacement._team = tool._team
        replacement.message_manager = tool.message_manager
        getattr(ctx, module._BINDING)["target"] = (object(), replacement)
    elif fault == "foreign_team":
        tool._team = object()
    elif fault == "foreign_manager":
        tool.message_manager = object()
    else:
        base.scope.group.permission_rail.policy_evaluator = SimpleNamespace(scope=base.scope)
    assert _project(base, ctx)["recipient"] == {"kind": "unresolved"}


def test_reviewer_context_does_not_promote_a_tool_alias(monkeypatch):
    base, ctx, _tool = _reviewer_call(monkeypatch, {"to": "user"}, name="message_alias")
    assert "recipient" not in _project(base, ctx)


def test_reviewer_context_keeps_shared_turns_and_marks_only_current_single_mention(monkeypatch):
    turns = (
        RootIntentTurn("old", RootIntentTurnKind.FRESH, "@frontend old instruction"),
        RootIntentTurn("current", RootIntentTurnKind.STEER, "@frontend only document your work"),
        RootIntentTurn("current", RootIntentTurnKind.STEER, "@frontend @qa everyone stop"),
        RootIntentTurn("current", RootIntentTurnKind.STEER, "@unknown finish"),
        RootIntentTurn("current", RootIntentTurnKind.STEER, "All members must keep services running"),
    )
    base, ctx, _tool = _reviewer_call(monkeypatch, {}, name="bash", turns=turns)
    assert _project(base, ctx)["trusted_turn_delivery_hints"] == [
        {"turn_index": 0, "addressed_to": "unspecified"},
        {"turn_index": 1, "addressed_to": "frontend"},
        {"turn_index": 2, "addressed_to": "unspecified"},
        {"turn_index": 3, "addressed_to": "unspecified"},
        {"turn_index": 4, "addressed_to": "unspecified"},
    ]
    assert base.scope.session.context.trusted_turns is turns
    assert turns[1].text == "@frontend only document your work"


@pytest.mark.parametrize("fault", ["unverified", "other_agent", "missing_binding", "missing_call", "different_call_name"])
def test_optional_team_context_is_absent_without_live_owner_binding(monkeypatch, fault):
    base, ctx, _tool = _reviewer_call(monkeypatch, {"to": "user"})
    if fault == "unverified":
        base.scope.verified = False
    elif fault == "other_agent":
        ctx.agent = object()
    elif fault == "missing_binding":
        delattr(ctx, module._BINDING)
    elif fault == "different_call_name":
        ctx.inputs.tool_call.name = "bash"
    else:
        assert module._TeamPermissionBase.reviewer_team_context(base, ctx) is None
        return
    assert _project(base, ctx) is None
    base.scope.check_binding.assert_not_called()


def test_reviewer_context_preserves_existing_binding_failure(monkeypatch):
    base, ctx, _tool = _reviewer_call(monkeypatch, {"to": "user"})
    base.scope.check_binding.side_effect = RuntimeError("stale invocation")
    with pytest.raises(RuntimeError, match="stale invocation"):
        _project(base, ctx)


@pytest.mark.asyncio
async def test_native_team_owner_reaches_reviewer_transport(monkeypatch, tmp_path):
    import json
    from unittest.mock import AsyncMock
    from openjiuwen.core.runner import Runner
    from jiuwenswarm.agents.harness.common.rails.permissions._auto_permission.models import PermissionHandlingResult
    from jiuwenswarm.agents.harness.common.rails.permissions._auto_permission.reviewer_execution import (
        AutoPermissionReviewerExecutionMixin,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.auto_reviewer import AutoReviewer
    from jiuwenswarm.agents.harness.common.rails.permissions.root_context import OriginalUserIntentEvidence, UserIntentSource
    from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
        TOOL_INVOCATION_CONTEXT_ATTRIBUTE,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_decision_facts import (
        DecisionRoute, build_tool_decision_facts,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_invocation_key import ToolInvocationKeyV1

    turns = (RootIntentTurn("current", RootIntentTurnKind.FRESH, "@qa report the login page results to me"),)
    context = RootDecisionContext("root", "current", "web", turns)
    state = module.TeamSmartPermissionSession("root", 1, context=context, team_name="team")
    backend = SimpleNamespace(team_name="team", member_name="qa", message_manager=object())
    tool = module.SendMessageTool(backend.message_manager, lambda *_args: "message", backend)
    monkeypatch.setattr(Runner.resource_mgr, "get_tool", lambda *_args, **_kwargs: tool)
    operation = SimpleNamespace(mode="test-provider")
    scope = module._MemberScope(state, "qa", "qa", "teammate", backend, operation, {}, None, None)
    scope.agent = SimpleNamespace(react_agent=SimpleNamespace(
        ability_manager=SimpleNamespace(get=lambda _name: tool.card),
    ))
    scope.verified = True
    state.members["qa"] = scope
    evaluator = object.__new__(module._TeamPolicyEvaluator)
    evaluator.scope = scope
    scope.group = SimpleNamespace(permission_rail=SimpleNamespace(policy_evaluator=evaluator))
    args = {"to": "user", "content": "Login page verified"}
    ctx = SimpleNamespace(agent=scope.agent.react_agent, extra={}, inputs=SimpleNamespace(
        tool_name="send_message", tool_call=SimpleNamespace(
            id="call", name="send_message", arguments=json.dumps(args),
        ),
    ))
    binding = {"target": (tool.card, tool), "revision": state.revision, "action": None}
    setattr(ctx, module._BINDING, binding)
    setattr(ctx, TOOL_INVOCATION_CONTEXT_ATTRIBUTE, ToolInvocationKeyV1("invocation", "root", "current", "agent", "qa", "call"))
    base = SimpleNamespace(scope=scope, parse_tool_args=module._TeamPermissionBase.parse_tool_args)
    base.reviewer_team_context = lambda callback: module._TeamPermissionBase.reviewer_team_context(base, callback)
    observed = []

    class Client:
        async def assess(self, request):
            observed.append(request.to_json_dict())
            return "{}"

    class Reviewed(RuntimeError):
        pass

    # Stop after the real Reviewer client returned, before terminal/audit handling.
    host = SimpleNamespace(
        base_rail=base, session_artifact_paths=None,
        _recent_url_sources=lambda _sid: (),
        _reviewer_route=lambda *_args, **_kwargs: DecisionRoute("ask", "semantic", "semantic_reviewer"),
        _maybe_allow_deterministic_sandbox_scope=AsyncMock(return_value=PermissionHandlingResult(False, None, "")),
        auto_reviewer=AutoReviewer(client=Client()),
        _local_audit_details=Mock(side_effect=Reviewed),
    )
    facts = build_tool_decision_facts("send_message", args, workspace_root=tmp_path, original_args_were_valid_object=True)
    token = module._CURRENT_CALL.set((scope, ctx))
    try:
        with pytest.raises(Reviewed):
            await AutoPermissionReviewerExecutionMixin._maybe_run_reviewer(
                host, facts, policy_level="ask", policy_reason="configured ask",
                session_id="root", request_id="current", tool_call_id="call", user_input=None,
                original_user_intent=OriginalUserIntentEvidence(UserIntentSource.HOST_USER_MESSAGE, turns[0].text, context),
                domain_route=None, runtime_ctx=ctx,
            )
    finally:
        module._CURRENT_CALL.reset(token)
    assert len(observed) == 1
    evidence = observed[0]["review_evidence"]
    assert evidence["team_context"]["recipient"] == {"kind": "current_team_user"}
    assert evidence["team_context"]["execution_member"] == {"name": "qa", "role": "teammate"}
    assert evidence["team_context"]["trusted_turn_delivery_hints"] == [{"turn_index": 0, "addressed_to": "qa"}]
    assert evidence["user_intent"]["trusted_user_turns"][0]["text"] == turns[0].text
    assert binding["action"] == ("send_message", module.approval_arguments_digest(args))


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    "valid", "wrong_session", "wrong_team", "reassigned", "multiple", "missing", "stale", "cancelled",
    "leader", "timeout", "unavailable", "oversized", "placeholder", "invalid_title", "abort", "cancel",
])
async def test_current_task_is_optional_observed_assignment(monkeypatch, scenario):
    import asyncio
    from unittest.mock import AsyncMock

    base, ctx, _ = _reviewer_call(monkeypatch, {"task_id": "forged"}, name="bash")
    scope = base.scope
    scope.session.session_id = "root"
    scope.session.team_name = "team"
    task = SimpleNamespace(
        team_name="team", assignee="qa", task_id="real", status="in_progress", revision=2,
        observed_revision=2, title="QA", content="Review login",
    )
    read = AsyncMock(return_value=[task])
    manager = SimpleNamespace(team_name="team", member_name="qa", get_tasks_by_assignee=read)
    scope.backend.task_manager = manager
    monkeypatch.setattr(module, "get_session_id", lambda: "other" if scenario == "wrong_session" else "root")
    if scenario == "leader":
        scope.role = "leader"
    if scenario == "wrong_team":
        task.team_name = "other"
    if scenario == "reassigned":
        task.assignee = "frontend"
    if scenario == "multiple":
        read.return_value = [task, task]
    if scenario == "missing":
        read.return_value = []
    if scenario == "cancelled":
        task.status = "cancelled"
    if scenario == "stale":
        task.revision += 1
    if scenario == "oversized":
        task.content = "读" * 1500
    if scenario == "placeholder":
        task.content = module.CONTENT_IN_FILE
    if scenario == "invalid_title":
        task.title = "\ud800"
    if scenario == "unavailable":
        read.side_effect = OSError()
    if scenario == "timeout":
        read.side_effect = TimeoutError()
    if scenario == "abort":
        read.side_effect = module.AbortError(reason="test")
    if scenario == "cancel":
        read.side_effect = asyncio.CancelledError()
    base.reviewer_team_context = lambda context: module._TeamPermissionBase.reviewer_team_context(base, context)
    token = module._CURRENT_CALL.set((scope, ctx))
    try:
        if scenario in ("abort", "cancel"):
            with pytest.raises(module.AbortError if scenario == "abort" else asyncio.CancelledError):
                await module._TeamPermissionBase.reviewer_current_task(base, ctx)
            return
        snapshot = await module._TeamPermissionBase.reviewer_current_task(base, ctx)
    finally:
        module._CURRENT_CALL.reset(token)
    if scenario in ("wrong_session", "leader"):
        read.assert_not_awaited()
    else:
        read.assert_awaited_once_with("qa", status="in_progress")
    if scenario == "valid":
        assert snapshot.task_id == "real"
        assert snapshot.evidence == {"title": "QA", "content": "Review login"}
    elif scenario == "oversized":
        # Preserve the complete snapshot for revalidation, truncate only on the wire.
        assert snapshot.content == task.content
    elif scenario == "placeholder":
        assert snapshot.evidence == {"title": "QA"}
    else:
        assert snapshot is None

def _smart_assembly(monkeypatch, tmp_path, *, session_id="team-root-1"):
    """Drive the real build_team_smart_permission_rails assembly path."""
    from openjiuwen.core.sys_operation import OperationMode
    from openjiuwen.harness.schema.build_context import PARENT_SYS_OPERATION_EXTRAS_KEY
    from jiuwenswarm.agents.harness.common.rails.permissions import permissions_layers
    from jiuwenswarm.agents.harness.team.rails.team_smart_permission_rail import (
        TeamSmartPermissionSession,
    )
    from jiuwenswarm.common import config as swarm_config
    from jiuwenswarm.common import paths as swarm_paths

    monkeypatch.setattr(permissions_layers, "load_user_permissions", lambda: {})
    monkeypatch.setattr(permissions_layers, "load_session_permissions", lambda _sid: {})
    monkeypatch.setattr(swarm_config, "get_config", lambda: {})
    monkeypatch.setattr(swarm_paths, "get_config_file", lambda: str(tmp_path / "config.yaml"))
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers.is_enterprise", lambda: False,
    )

    config = {
        "enabled": True, "schema": "tiered_policy", "mode": "auto",
        "package_builtin_rules": False, "defaults": {"*": "allow"},
        "tools": {"bash": "allow"}, "shell_allowlist": None,
        "auto": {"enabled": True},
        "file_guard": {"enabled": True,
                       "defaults": {"read": "allow", "write": "allow", "exec": "ask"},
                       "workspace": {"read": "allow", "write": "allow", "exec": "ask"}},
    }
    session = TeamSmartPermissionSession(session_id=session_id, generation=0)
    operation = SimpleNamespace(mode=OperationMode.LOCAL)
    context = SimpleNamespace(
        extras={
            "swarm.team_smart_permission_session": session,
            PARENT_SYS_OPERATION_EXTRAS_KEY: operation,
            "_parent_model": None,
        },
        role="leader", member_card_id="member-1", session_id=session_id,
        workspace=SimpleNamespace(root_path=None), project_dir=tmp_path,
        resolve_member_work_dir=lambda: tmp_path, channel_id="web", language="zh",
    )
    backend = SimpleNamespace(member_name="leader", leader_member_name="leader", team_name="team-1")
    rails = module.build_team_smart_permission_rails(context, config, backend, {"bash": "ask"})
    return rails, session, session_id


def test_team_smart_assembly_survives_the_manager_permission_key(monkeypatch, tmp_path):
    """The Team factory must accept the session key build_permission_rail publishes.

    build_permission_rail 按 manager key 寻址，向 base_rail_factory 固定下发
    permission_key；_TeamPermissionBase 覆写 __init__ 时丢掉该参数曾直接
    TypeError，阻断 Work/Code 原生 Team 智能审批的首次请求。锁定真实装配
    路径与 key 归属（并行会话各持独立 key，互不覆盖）。
    """
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
    from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import (
        AutoPermissionInterruptRail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import session_permission_key

    rails, session, session_id = _smart_assembly(monkeypatch, tmp_path)
    auto_rail = next(rail for rail in rails if isinstance(rail, AutoPermissionInterruptRail))
    assert isinstance(auto_rail.base_rail, module._TeamPermissionBase)
    assert isinstance(auto_rail.base_rail, PermissionInterruptRail)
    # Manager addressing: every member rail of this session lands on the same key.
    assert auto_rail.base_rail.permission_key == session_permission_key(session_id)
    session.close()
