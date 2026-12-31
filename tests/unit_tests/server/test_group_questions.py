"""Group ask-user ownership, browser recovery and native interrupt resumption."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.foundation.llm import ToolCall
from openjiuwen.harness.rails.interrupt.interrupt_base import InterruptResult

from jiuwenswarm.agents.swarm.group_questions import GroupAskUserRail
from jiuwenswarm.server.runtime.group_questions import GroupQuestions, register_question_target
from jiuwenswarm.server.runtime.group_execution import GroupExecutions
from jiuwenswarm.server.runtime import group_service as gs
from tests.unit_tests.server.test_group_service import service, create


class QuestionOwner:
    def __init__(self):
        self.send = AsyncMock()
        self.send_input = AsyncMock(side_effect=RuntimeError("interaction_terminated"))


@pytest.mark.asyncio
async def test_restored_question_binds_owner_before_another_invoke(service, push, monkeypatch):
    from jiuwenswarm.server.runtime import group_questions as questions

    group = await create(service)
    context = SimpleNamespace(session_id=group["group_id"], member_name="advisor", language="cn")
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], group["group_id"], "advisor", owner)
    store = GroupQuestions(group["group_id"])
    await store.ask({"request_id": "restored", "questions": [{"question": "Budget?"}]}, target, "advisor", None)
    monkeypatch.delitem(questions._targets, target)
    restored = QuestionOwner()
    restored.ability_manager = Mock()
    rail = GroupAskUserRail(context, {})
    rail.init(restored)
    pending = store.pending()
    assert len(pending) == 1
    await store.answer(pending[0]["request_id"], [{"question": "Budget?", "custom_input": "2000"}])
    restored.send.assert_awaited_once()
    owner.send.assert_not_awaited()


@pytest.fixture
def push(monkeypatch):
    from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

    sender = AsyncMock(return_value=True)
    monkeypatch.setattr(WebSocketGatewayPushTransport, "send_push", sender)
    return sender


@pytest.mark.asyncio
async def test_native_ask_rail_publishes_and_answer_resumes_exact_owner(service, push):
    group = await create(service)
    owner = QuestionOwner()
    context = SimpleNamespace(session_id=group["group_id"], member_name="advisor", language="cn")
    rail = GroupAskUserRail(context, {})
    ctx = SimpleNamespace(agent=owner)
    await rail.before_invoke(ctx)
    call = ToolCall(id="native-one", type="function", name="ask_user", arguments=json.dumps({
        "questions": [{"question": "预算是多少？", "header": "预算", "options": [{"label": "经济"}, {"label": "舒适"}]}],
    }))
    decision = await rail.resolve_interrupt(ctx, call, None)
    assert isinstance(decision, InterruptResult)
    pending = service.get(group["group_id"], user_id="owner", channel_id="web")["pending_questions"]
    assert len(pending) == 1
    question = pending[0]
    assert question["request_id"] != call.id
    assert "target" not in question
    payload = push.await_args.args[0]["payload"]
    assert payload["event_type"] == "chat.ask_user_question"
    assert payload["group_id"] == group["group_id"]
    answers = [{"question": "预算是多少？", "selected_options": ["舒适"], "custom_input": "每人 2000 元"}]
    store = GroupQuestions(group["group_id"])
    result = await store.answer(question["request_id"], answers)
    assert result["accepted"]
    assert owner.send.await_count == 1
    owner.send_input.assert_not_awaited()
    native = owner.send.await_args.args[0]
    assert native.user_inputs[call.id]["answers"]["预算是多少？"] == ["舒适", "每人 2000 元"]
    assert store.pending() == []
    assert (await store.answer(question["request_id"], answers))["accepted"]
    assert owner.send.await_count == 1
    with pytest.raises(gs.GroupError, match="another answer"):
        await store.answer(question["request_id"], [{"question": "预算是多少？", "selected_options": ["经济"]}])


@pytest.mark.asyncio
async def test_same_native_id_from_concurrent_members_does_not_cross_resume(service, push):
    group = await create(service)
    owners = [QuestionOwner(), QuestionOwner()]
    store = GroupQuestions(group["group_id"])
    for index, owner in enumerate(owners):
        target = register_question_target(group["group_id"], f"private-{index}", "team_leader", owner)
        await store.ask({"request_id": "call-1", "questions": [{"question": "Continue?", "options": []}]},
                        target, f"member-{index}", None)
    pending = store.pending()
    assert len(pending) == 2
    assert pending[0]["request_id"] != pending[1]["request_id"]
    await store.answer(pending[1]["request_id"], [{"question": "Continue?", "selected_options": [], "custom_input": "Yes"}])
    owners[0].send.assert_not_awaited()
    owners[1].send.assert_awaited_once()
    assert len(store.pending()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ended", "missing_owner", "wrong_question", "empty", "resume_error"])
async def test_invalid_or_stale_question_does_not_lose_pending_state(service, push, case):
    group = await create(service, members=[{"kind": "agent_template", "id": "one", "member_name": "advisor"}])
    owner = QuestionOwner()
    store = GroupQuestions(group["group_id"])
    target = register_question_target(group["group_id"], "private", "leader", owner)
    execution = (await GroupExecutions(group["group_id"]).create(["advisor"], "Work", "question", defer_card=True))[0]
    await store.ask({"request_id": "native", "questions": [{"question": "Q?", "options": []}]},
                    "missing" if case == "missing_owner" else target, "advisor", execution["execution_id"])
    question = store.public(next(iter(store.read().values())))
    answers = [{"question": "Q?", "selected_options": [], "custom_input": "Yes"}]
    if case == "ended":
        await GroupExecutions(group["group_id"]).update(execution["execution_id"], status="cancelled")
    elif case == "wrong_question":
        answers[0]["question"] = "Other?"
    elif case == "empty":
        answers[0]["custom_input"] = ""
    elif case == "resume_error":
        owner.send.side_effect = RuntimeError("unavailable")
    with pytest.raises((gs.GroupError, RuntimeError)):
        await store.answer(question["request_id"], answers)
    assert store.read()[question["request_id"]]["status"] == "pending"
    if case != "resume_error":
        owner.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_pending_question_prevents_missing_result_interruption(service, push):
    from jiuwenswarm.agents.swarm.group_execution import GroupTaskPolicyRail

    group = await create(service, members=[{"kind": "agent_template", "id": "one", "member_name": "advisor"}])
    record = (await GroupExecutions(group["group_id"]).create(["advisor"], "Work", "pending", defer_card=True))[0]
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], group["group_id"], "advisor", owner)
    await GroupQuestions(group["group_id"]).ask({"request_id": "native", "questions": [{"question": "Q?"}]},
                                             target, "advisor", record["execution_id"])
    await GroupTaskPolicyRail(SimpleNamespace(session_id=group["group_id"], member_name="advisor")).after_invoke(None)
    assert GroupExecutions(group["group_id"]).get(record["execution_id"])["status"] == "queued"


@pytest.mark.asyncio
async def test_plain_question_uses_existing_normalization_and_failed_push_is_recoverable(service, push):
    group = await create(service)
    owner = QuestionOwner()
    context = SimpleNamespace(session_id=group["group_id"], member_name="advisor", language="cn")
    rail = GroupAskUserRail(context, {})
    ctx = SimpleNamespace(agent=owner)
    await rail.before_invoke(ctx)
    push.side_effect = OSError("offline")
    call = ToolCall(id="plain", type="function", name="ask_user", arguments=json.dumps({"query": "你从哪里出发？"}))
    assert isinstance(await rail.resolve_interrupt(ctx, call, None), InterruptResult)
    pending = GroupQuestions(group["group_id"]).pending()
    assert len(pending) == 1 and pending[0]["questions"][0]["question"] == "你从哪里出发？"
    push.side_effect = None
    answers = [{"question": "你从哪里出发？", "selected_options": [], "custom_input": "上海"}]
    await GroupQuestions(group["group_id"]).answer(pending[0]["request_id"], answers)
    native = owner.send.await_args.args[0]
    resolved = await rail.resolve_interrupt(ctx, call, native.user_inputs[call.id])
    assert not isinstance(resolved, InterruptResult)
    assert "上海" in str(resolved.tool_result)


@pytest.mark.asyncio
async def test_ended_question_owner_is_not_restored_as_an_unanswerable_card(service, push):
    import gc

    group = await create(service)
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], "private", "leader", owner)
    store = GroupQuestions(group["group_id"])
    await store.ask({"request_id": "lost-owner", "questions": [{"question": "Q?"}]}, target, "advisor", None)
    assert len(store.pending()) == 1
    del owner
    gc.collect()
    assert store.pending() == []
    assert len(store.read()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_send', [False, True])
async def test_answers_are_visible_before_native_resume_and_rollback_on_failure(service, push, fail_send):
    group = await create(service)
    gid = group['group_id']
    owner = QuestionOwner()
    target = register_question_target(gid, gid, 'advisor', owner)
    store = GroupQuestions(gid)
    await store.ask({'request_id': 'native', 'questions': [{'question': 'Market?'}]}, target,
                    'advisor', None, client_message_id='original-org')
    key = next(iter(store.read()))
    answers = [{'question': 'Market?', 'custom_input': 'China'}]

    async def resume(query):
        record = store.read()[key]
        assert record['status'] == 'answered' and record['answers'] == answers
        assert record['client_message_id'] == 'original-org'
        if fail_send:
            raise RuntimeError('queue unavailable')

    owner.send.side_effect = resume
    if fail_send:
        with pytest.raises(RuntimeError, match='queue unavailable'):
            await store.answer(key, answers)
        assert store.read()[key]['status'] == 'pending'
        assert 'answers' not in store.read()[key]
    else:
        await store.answer(key, answers)
        await store.answer(key, answers)
        owner.send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['agent_template', 'agent_group', 'mixed', 'private'])
async def test_direct_clarification_does_not_acquire_organization_binding(service, push, kind):
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, InvokeInputs
    from jiuwenswarm.agents.swarm.group_turn import TURN_KEY
    from jiuwenswarm.agents.harness.common.rails.ask_user_contract import build_ask_user_interactive_input

    members = [{'kind': 'agent_template' if kind == 'agent_template' else 'agent_group',
                'id': 'one', 'member_name': 'advisor'}]
    if kind == 'mixed':
        members.append({'kind': 'agent_template', 'id': 'two', 'member_name': 'writer'})
    group = await create(service, members=members)
    gid = group['group_id']
    sid = 'private-session' if kind == 'private' else gid
    owner = QuestionOwner()
    rail = GroupAskUserRail(SimpleNamespace(session_id=sid, member_name='advisor'), {'group_id': gid})
    target = register_question_target(gid, sid, 'advisor', owner)
    store = GroupQuestions(gid)
    await store.ask({'request_id': 'native', 'questions': [{'question': 'Market?'}]}, target, 'advisor', None)
    query = build_ask_user_interactive_input('native', [{'question': 'Market?', 'custom_input': 'China'}])
    ctx = AgentCallbackContext(agent=owner, inputs=InvokeInputs(query=query))
    await rail.before_invoke(ctx)
    assert TURN_KEY not in ctx.extra


@pytest.mark.asyncio
@pytest.mark.parametrize('mismatch', ['native_id', 'target', 'member', 'private_execution'])
async def test_resume_does_not_restore_another_questions_org(service, push, mismatch):
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, InvokeInputs
    from jiuwenswarm.agents.swarm.group_turn import TURN_KEY
    from jiuwenswarm.agents.harness.common.rails.ask_user_contract import build_ask_user_interactive_input

    group = await create(service)
    gid = group['group_id']
    owner = QuestionOwner()
    target = register_question_target(gid, gid, 'advisor', owner)
    store = GroupQuestions(gid)
    await store.ask({'request_id': 'native', 'questions': [{'question': 'Market?'}]},
                    'other-target' if mismatch == 'target' else target,
                    'other-member' if mismatch == 'member' else 'advisor',
                    'private-execution' if mismatch == 'private_execution' else None,
                    client_message_id='other-org')
    query = build_ask_user_interactive_input('unrelated' if mismatch == 'native_id' else 'native',
                                             [{'question': 'Market?', 'custom_input': 'China'}])
    ctx = AgentCallbackContext(agent=owner, inputs=InvokeInputs(query=query))
    rail = GroupAskUserRail(SimpleNamespace(session_id=gid, member_name='advisor'), {})
    await rail.before_invoke(ctx)
    assert TURN_KEY not in ctx.extra


@pytest.mark.asyncio
async def test_colleague_permission_question_resumes_exact_tool_call(service, push):
    group = await create(service)
    manager = Mock()
    manager.is_swarmchat_approval_pending.return_value = True
    manager.answer_swarmchat_approval = AsyncMock()
    target = register_question_target(group["group_id"], "colleague-session", "advisor", manager)
    store = GroupQuestions(group["group_id"])
    await store.ask({"request_id": "approval-1", "questions": [{
        "question": "Approve operation?", "options": [
            {"label": "Allow", "tool_call_id": "call-1"}, {"label": "Deny"},
        ],
    }]}, target, "advisor", None, source="colleague_permission")
    pending, = store.pending()
    await store.answer(pending["request_id"], [{"question": "Approve operation?", "selected_options": ["Allow"]}])
    manager.answer_swarmchat_approval.assert_awaited_once_with(
        group["group_id"], "approval-1", "approve", tool_call_id="call-1",
    )
    assert not store.pending()
    assert push.await_args.args[-1]["payload"]["event_type"] == "chat.ask_user_answer"
    assert push.await_args.args[-1]["payload"]["request_id"] == pending["request_id"]


async def test_colleague_approval_shows_distinct_redacted_call_details(monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from jiuwenswarm.server.jiuwenmate.swarmchat import bridge
    from jiuwenswarm.server.runtime import group_questions

    monkeypatch.setattr(bridge, "require_membership", lambda *args: (
        {"group_id": "group", "name": "Project chat"}, {"member_name": "mate"},
    ))
    monkeypatch.setattr(group_questions, "register_question_target", lambda *args: "target")
    ask = AsyncMock()
    monkeypatch.setattr(group_questions, "GroupQuestions", lambda *args: SimpleNamespace(ask=ask))
    calls = [
        {"tool_name": "bash", "tool_call_id": "call-1",
         "arguments": json.dumps({"description": "Inspect repository", "command": "git status"})},
        {"tool_name": "bash", "tool_call_id": "call-2",
         "arguments": json.dumps({"description": "Fetch summary", "command": "API_KEY=secret-value ./summary"})},
    ]
    await bridge.publish_permission_approval(object(), SimpleNamespace(
        route=SimpleNamespace(target_id="group"), agent_id="mate", session_id="session",
        approval_id="approval", intercepted=calls,
    ))
    question = ask.await_args.args[0]["questions"][0]
    assert "Project chat" in question["question"]
    first, second, reject = question["options"]
    assert first["tool_call_id"] == "call-1" and "git status" in first["description"]
    assert second["tool_call_id"] == "call-2" and "Fetch summary" in second["description"]
    assert "secret-value" not in second["description"]
    assert "tool_call_id" not in reject


@pytest.mark.asyncio
async def test_group_permission_rail_publishes_card_and_resumes_owner(service, push, monkeypatch):
    from openjiuwen.core.runner.callback import AbortError
    from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
    from openjiuwen.core.single_agent.interrupt.response import ToolCallInterruptRequest
    from jiuwenswarm.agents.swarm.group_questions import GroupPermissionInterruptRail
    from jiuwenswarm.server.runtime import group_questions as gq_mod

    monkeypatch.setattr(gq_mod, "is_enterprise", lambda: False)
    group = await create(service)
    owner = QuestionOwner()
    context = SimpleNamespace(session_id=group["group_id"], member_name="advisor", language="cn")
    request = ToolCallInterruptRequest(
        tool_call_id="perm-call-1",
        tool_name="write_file",
        message="Allow writing /tmp/demo.txt?",
    )

    class FakePermissionRail:
        priority = 90

        def init(self, agent):
            self.agent = agent

        def get_callbacks(self):
            from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent

            return {AgentCallbackEvent.BEFORE_TOOL_CALL: self.before_tool_call}

        async def before_tool_call(self, ctx):
            raise AbortError(
                "permission required",
                cause=ToolInterruptException(request=request, tool_call=ctx.inputs.tool_call),
                is_error=False,
            )

    rail = GroupPermissionInterruptRail(FakePermissionRail(), context)
    rail.init(owner)
    call = ToolCall(id="perm-call-1", type="function", name="write_file", arguments="{}")
    ctx = SimpleNamespace(agent=owner, inputs=SimpleNamespace(tool_call=call))
    with pytest.raises(AbortError):
        await rail.before_tool_call(ctx)

    pending = service.get(group["group_id"], user_id="owner", channel_id="web")["pending_questions"]
    assert len(pending) == 1
    card = pending[0]
    assert card["source"] == "permission_interrupt"
    assert card["member_name"] == "advisor"
    assert card["request_id"] != call.id
    pushed = push.await_args.args[0]["payload"]
    assert pushed["event_type"] == "chat.ask_user_question"
    assert pushed["source"] == "permission_interrupt"
    assert pushed["group_id"] == group["group_id"]

    question_text = card["questions"][0]["question"]
    store = GroupQuestions(group["group_id"])
    result = await store.answer(
        card["request_id"],
        [{"question": question_text, "selected_options": ["allow_once"]}],
    )
    assert result["accepted"] is True
    owner.send.assert_awaited_once()
    native = owner.send.await_args.args[0]
    assert native.user_inputs["perm-call-1"] == {
        "approved": True,
        "auto_confirm": False,
        "feedback": "",
    }
    assert store.pending() == []
    assert push.await_args.args[0]["payload"]["event_type"] == "chat.ask_user_answer"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("choice", "custom_input", "enterprise", "expected"),
    [
        ("allow_once", "", False, {"approved": True, "auto_confirm": False, "feedback": ""}),
        ("session_allow", "", False, {"approved": True, "auto_confirm": True, "persist_allow": False, "feedback": ""}),
        ("always_allow", "", False, {"approved": True, "auto_confirm": True, "persist_allow": True, "feedback": ""}),
        ("always_allow", "", True, {"approved": True, "auto_confirm": True, "persist_allow": False, "feedback": ""}),
        ("reject", "Not needed", False, {"approved": False, "auto_confirm": False, "feedback": "Not needed"}),
    ],
)
async def test_group_permission_answer_maps_decisions_and_enterprise_policy(
    service, push, monkeypatch, choice, custom_input, enterprise, expected,
):
    from jiuwenswarm.server.runtime import group_questions as gq_mod

    monkeypatch.setattr(gq_mod, "is_enterprise", lambda: enterprise)
    group = await create(service)
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], group["group_id"], "advisor", owner)
    store = GroupQuestions(group["group_id"])
    payload = {
        "request_id": "perm-native",
        "questions": [{
            "question": "Allow command?",
            "options": [
                {"value": "allow_once", "label": "Allow once"},
                {"value": "session_allow", "label": "Session allow"},
                {"value": "always_allow", "label": "Always allow"},
                {"value": "reject", "label": "Reject"},
            ],
        }],
    }
    await store.ask(payload, target, "advisor", None, source="permission_interrupt")
    card = store.pending()[0]
    answer_item = {"question": "Allow command?", "selected_options": [choice]}
    if custom_input:
        answer_item["custom_input"] = custom_input
    await store.answer(card["request_id"], [answer_item])
    native = owner.send.await_args.args[0]
    assert native.user_inputs["perm-native"] == expected


@pytest.mark.asyncio
async def test_group_permission_rail_rebinds_owner_on_cold_recovery(service, push, monkeypatch):
    from jiuwenswarm.agents.swarm.group_questions import GroupPermissionInterruptRail
    from jiuwenswarm.server.runtime import group_questions as questions

    group = await create(service)
    context = SimpleNamespace(session_id=group["group_id"], member_name="advisor", language="cn")
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], group["group_id"], "advisor", owner)
    store = GroupQuestions(group["group_id"])
    await store.ask(
        {
            "request_id": "perm-restored",
            "questions": [{
                "question": "Allow write?",
                "options": [
                    {"value": "allow_once", "label": "Allow once"},
                    {"value": "reject", "label": "Reject"},
                ],
            }],
        },
        target,
        "advisor",
        None,
        source="permission_interrupt",
    )
    monkeypatch.delitem(questions._targets, target)
    assert store.pending() == []

    restored = QuestionOwner()
    rail = GroupPermissionInterruptRail(SimpleNamespace(priority=90, init=lambda agent: None), context)
    rail.init(restored)
    pending = store.pending()
    assert len(pending) == 1
    await store.answer(
        pending[0]["request_id"],
        [{"question": "Allow write?", "selected_options": ["allow_once"]}],
    )
    restored.send.assert_awaited_once()
    owner.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["empty", "unoffered", "unknown", "resume_error"])
async def test_group_permission_answer_rejects_invalid_and_rolls_back(service, push, case):
    group = await create(service)
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], group["group_id"], "advisor", owner)
    store = GroupQuestions(group["group_id"])
    await store.ask(
        {
            "request_id": "perm-invalid",
            "questions": [{
                "question": "Allow command?",
                "options": [
                    {"value": "allow_once", "label": "Allow once"},
                    {"value": "reject", "label": "Reject"},
                ],
            }],
        },
        target,
        "advisor",
        None,
        source="permission_interrupt",
    )
    card = store.pending()[0]
    if case == "empty":
        answers = [{"question": "Allow command?", "selected_options": []}]
    elif case == "unoffered":
        answers = [{"question": "Allow command?", "selected_options": ["always_allow"]}]
    elif case == "unknown":
        answers = [{"question": "Allow command?", "selected_options": ["bogus"]}]
    else:
        answers = [{"question": "Allow command?", "selected_options": ["allow_once"]}]
        owner.send.side_effect = RuntimeError("owner disconnected")

    with pytest.raises((gs.GroupError, RuntimeError)):
        await store.answer(card["request_id"], answers)
    assert store.read()[card["request_id"]]["status"] == "pending"
    if case != "resume_error":
        owner.send.assert_not_awaited()


def test_build_permission_interrupt_wraps_only_group_chat_targets(monkeypatch):
    from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers
    from jiuwenswarm.agents.swarm.group_questions import GroupPermissionInterruptRail
    from jiuwenswarm.agents.swarm.providers.code_rails import build_permission_interrupt

    fake_rail = SimpleNamespace(priority=90)
    monkeypatch.setattr(interrupt_helpers, "build_permission_rail", lambda **kwargs: fake_rail)
    monkeypatch.setattr(interrupt_helpers, "apply_permission_trusted_dirs", lambda *args, **kwargs: None)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)

    def _ctx(request_metadata, session_id="group-1"):
        return SimpleNamespace(
            session_id=session_id,
            channel_id="web",
            mode="team.work.normal",
            member_name="advisor",
            role="teammate",
            model_name="test-model",
            permissions_config={"enabled": True},
            trusted_dirs=(),
            project_dir=None,
            config={},
            request_metadata=request_metadata,
        )

    outer = build_permission_interrupt({}, _ctx({"type": "group_chat", "group_members": []}))
    assert isinstance(outer, GroupPermissionInterruptRail)
    assert outer.group_id == "group-1"

    dynamic_member = build_permission_interrupt({}, _ctx({"mode": "team.work.normal", "group_members": []}))
    assert isinstance(dynamic_member, GroupPermissionInterruptRail)
    assert dynamic_member.group_id == "group-1"

    private_child = build_permission_interrupt(
        {"group_id": "group-1", "group_member_name": "proxy-expert", "group_execution_id": "exec-1"},
        _ctx({"type": "group_chat"}, session_id="group-run-child"),
    )
    assert isinstance(private_child, GroupPermissionInterruptRail)
    assert private_child.group_id == "group-1"
    assert private_child.member_name == "proxy-expert"
    assert private_child.execution_id == "exec-1"

    unscoped_child = build_permission_interrupt({}, _ctx({"type": "group_chat"}, session_id="group-run-child"))
    assert unscoped_child is fake_rail

    normal_team = build_permission_interrupt({}, _ctx({}))
    assert normal_team is fake_rail


def test_is_group_chat_team_spec_identifies_group_chat_only():
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _is_group_chat_team_spec

    assert _is_group_chat_team_spec(SimpleNamespace(conversation_mode="group_chat")) is True
    assert _is_group_chat_team_spec(SimpleNamespace(metadata={"group_members": []})) is True
    assert _is_group_chat_team_spec(
        SimpleNamespace(metadata={}, build_context=SimpleNamespace(request_metadata={"type": "group_chat"}))
    ) is True
    assert _is_group_chat_team_spec(
        SimpleNamespace(metadata={}, build_context=SimpleNamespace(request_metadata={}))
    ) is False


@pytest.mark.asyncio
async def test_real_permission_rail_interrupt_and_resume_roundtrip(service, push, monkeypatch):
    from openjiuwen.core.foundation.llm import AssistantMessage
    from openjiuwen.core.runner.callback import AbortError
    from openjiuwen.core.single_agent.interrupt.handler import ToolInterruptHandler
    from openjiuwen.core.single_agent.interrupt.state import (
        RESUME_INTERRUPT_ANSWERS_KEY,
        ToolInterruptEntry,
        ToolInterruptionState,
        issue_interrupt_id,
    )
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
    from jiuwenswarm.agents.swarm.group_questions import GroupPermissionInterruptRail
    from jiuwenswarm.agents.swarm.providers.code_rails import build_permission_interrupt
    from jiuwenswarm.server.runtime import group_questions as gq_mod

    monkeypatch.setattr(gq_mod, "is_enterprise", lambda: False)
    group = await create(service)
    owner = QuestionOwner()
    build_ctx = SimpleNamespace(
        session_id=group["group_id"],
        channel_id="web",
        mode="team.work.normal",
        member_name="advisor",
        role="teammate",
        model_name="gpt-4",
        permissions_config={"enabled": True, "tools": {"bash": "ask"}},
        trusted_dirs=(),
        project_dir=None,
        config={"permissions": {"enabled": True, "tools": {"bash": "ask"}}},
        request_metadata={"type": "group_chat", "group_members": [{"member_name": "advisor"}]},
    )
    rail = build_permission_interrupt(
        {"permissions_config": {"enabled": True, "tools": {"bash": "ask"}}},
        build_ctx,
    )
    assert isinstance(rail, GroupPermissionInterruptRail)
    rail.init(owner)

    # Inner ReActAgent does not expose .send(); init() target must stay bound to the outer owner.
    inner_agent = SimpleNamespace()
    tool_call = ToolCall(id="call_real_bash", type="function", name="bash", arguments=json.dumps({"command": "ls"}))
    cb_ctx = AgentCallbackContext(
        agent=inner_agent,
        inputs=ToolCallInputs(tool_call=tool_call, tool_name="bash", tool_args={"command": "ls"}),
    )
    with pytest.raises(AbortError) as exc_info:
        await rail.before_tool_call(cb_ctx)

    req = (getattr(exc_info.value, "cause", None) or getattr(exc_info.value, "__cause__", None)).request
    issue_interrupt_id(req, tool_call.id, {})
    state = ToolInterruptionState(
        ai_message=AssistantMessage(content="", tool_calls=[tool_call]),
        iteration=0,
        interrupted_tools={tool_call.id: ToolInterruptEntry(tool_call=tool_call, interrupt_requests={tool_call.id: req})},
    )

    store = GroupQuestions(group["group_id"])
    card, = store.pending()
    assert card["source"] == "permission_interrupt"
    await store.answer(
        card["request_id"],
        [{"question": card["questions"][0]["question"], "selected_options": ["allow_once"]}],
    )
    owner.send.assert_awaited_once()
    interactive_input = owner.send.await_args.args[0]
    fresh = ToolInterruptHandler._attribute_answers(state, interactive_input)
    assert len(fresh) == 1
    call_answers = {tool_call.id: {ans.owner: ans for ans in fresh.values()}}
    resume_ctx = AgentCallbackContext(
        agent=inner_agent,
        inputs=ToolCallInputs(tool_call=tool_call, tool_name="bash", tool_args={"command": "ls"}),
        extra={RESUME_INTERRUPT_ANSWERS_KEY: call_answers},
    )
    await rail.before_tool_call(resume_ctx)
    assert resume_ctx.extra.get("_skip_tool") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selected", "expected"),
    [
        ("allow_once", {"approved": True, "auto_confirm": False, "feedback": ""}),
        ("本次允许", {"approved": True, "auto_confirm": False, "feedback": ""}),
        ("reject", {"approved": False, "auto_confirm": False, "feedback": "User rejected the tool call."}),
        ("拒绝", {"approved": False, "auto_confirm": False, "feedback": "User rejected the tool call."}),
    ],
)
async def test_group_confirm_interrupt_accepts_value_and_label(service, push, selected, expected):
    group = await create(service)
    owner = QuestionOwner()
    target = register_question_target(group["group_id"], group["group_id"], "advisor", owner)
    store = GroupQuestions(group["group_id"])
    payload = {
        "request_id": "confirm-native",
        "questions": [{
            "question": "Confirm action?",
            "options": [
                {"value": "allow_once", "label": "本次允许"},
                {"value": "reject", "label": "拒绝"},
            ],
        }],
    }
    await store.ask(payload, target, "advisor", None, source="confirm_interrupt")
    card, = store.pending()
    assert card["source"] == "confirm_interrupt"
    await store.answer(
        card["request_id"],
        [{"question": "Confirm action?", "selected_options": [selected]}],
    )
    owner.send.assert_awaited_once()
    native = owner.send.await_args.args[0]
    assert native.user_inputs["confirm-native"] == expected


@pytest.mark.asyncio
async def test_group_permission_rail_wraps_actual_registered_callbacks_and_preserves_identity(service, push):
    from openjiuwen.core.runner.callback import AbortError
    from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
    from openjiuwen.core.single_agent.interrupt.response import ToolCallInterruptRequest
    from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
    from jiuwenswarm.agents.swarm.group_questions import GroupPermissionInterruptRail

    group = await create(service)
    owner = QuestionOwner()
    context = SimpleNamespace(session_id=group["group_id"], member_name="advisor", language="cn")
    request = ToolCallInterruptRequest(
        tool_call_id="custom-cb-call",
        tool_name="write_file",
        message="Allow writing file?",
    )
    invoke_seen = []

    class CustomCallbackRail:
        priority = 90

        def get_callbacks(self):
            return {
                AgentCallbackEvent.BEFORE_INVOKE: self._refresh_policy,
                AgentCallbackEvent.BEFORE_TOOL_CALL: self._guard_tool,
            }

        async def _refresh_policy(self, ctx):
            invoke_seen.append(ctx)

        async def _guard_tool(self, ctx):
            raise AbortError(
                "permission required",
                cause=ToolInterruptException(request=request, tool_call=ctx.inputs.tool_call),
                is_error=False,
            )

    rail = GroupPermissionInterruptRail(CustomCallbackRail(), context)
    first_cbs = rail.get_callbacks()
    second_cbs = rail.get_callbacks()
    assert first_cbs[AgentCallbackEvent.BEFORE_INVOKE] is second_cbs[AgentCallbackEvent.BEFORE_INVOKE]
    assert first_cbs[AgentCallbackEvent.BEFORE_TOOL_CALL] is second_cbs[AgentCallbackEvent.BEFORE_TOOL_CALL]

    invoke_ctx = SimpleNamespace(agent=owner)
    await first_cbs[AgentCallbackEvent.BEFORE_INVOKE](invoke_ctx)
    assert invoke_seen == [invoke_ctx]

    call = ToolCall(id="custom-cb-call", type="function", name="write_file", arguments="{}")
    tool_ctx = SimpleNamespace(agent=SimpleNamespace(), inputs=SimpleNamespace(tool_call=call))
    with pytest.raises(AbortError):
        await first_cbs[AgentCallbackEvent.BEFORE_TOOL_CALL](tool_ctx)

    pending = GroupQuestions(group["group_id"]).pending()
    assert len(pending) == 1
    assert pending[0]["source"] == "permission_interrupt"
