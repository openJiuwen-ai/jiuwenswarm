# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Ordinary subagent permissions through the native rail and parent answer router."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.runner.callback import AbortError
from openjiuwen.harness.execution_subject import ExecutionSubject, execution_subject_scope
from openjiuwen.harness.security.skill_authorization.subagent_approval_registry import get_subagent_approval_registry
from openjiuwen.harness.subagent_runtime.instance import SubagentInstance
from openjiuwen.harness.subagent_runtime.models import SubagentStatusKind, UserInputOp

from jiuwenswarm.agents.harness.common.rails.interrupt import interrupt_helpers as interrupts
from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.subagents import resolve_subagent_approval
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import TOOL_PERMISSION_CHANNEL_ID
from jiuwenswarm.runtime.run_permissions import RUN_PERMISSIONS
from tests.unit_tests.agentserver.permissions.test_shared_remember_chain import context


PARENT = "web_parent"
CHILD = "child_gp"
SUBJECT = ExecutionSubject(subject_id=f"subagent:{CHILD}", display_name="general-purpose", kind="subagent", session_id=CHILD)
POLICY = {"enabled": True, "tools": {"read_file": "ask"}, "file_guard": {"enabled": False}}


@pytest.fixture
def rail(tmp_path):
    token = TOOL_PERMISSION_CHANNEL_ID.set("web")
    try:
        yield interrupts.build_permission_rail({"permissions": POLICY}, session_id=PARENT, workspace_root=tmp_path)
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(token)


def parent_turn(session_id=PARENT):
    cards = asyncio.Queue()
    turn = SimpleNamespace(session=SimpleNamespace(get_session_id=lambda: session_id, write_stream=cards.put))
    return turn, cards


def tool_context(call_id):
    return context(CHILD, "read_file", {"file_path": f"{call_id}.txt"}, call_id=call_id)


async def run_child(rail, ctx):
    with execution_subject_scope(SUBJECT), rail.permission_check_context(CHILD):
        await rail.before_tool_call(ctx)


async def next_card(cards):
    return (await asyncio.wait_for(cards.get(), 3)).payload


def answer(card, selection):
    params = {
        "request_id": card["request_id"], "source": card["source"],
        "agent_scope_id": card["agent_scope_id"], "answers": [{"selected_options": [selection]}],
    }
    assert interrupts.is_subagent_approval_answer(params, "web")
    assert resolve_subagent_approval(session_id=card["session_id"], request_id=card["request_id"], params=params, channel_id="web")


async def test_persistent_worker_waits_for_current_parent_across_turns(rail):
    finished = asyncio.Queue()

    async def stream(inputs, session):
        ctx = tool_context(inputs["query"])
        await rail.before_invoke(ctx)
        try:
            await rail.before_tool_call(ctx)
            assert not ctx.extra.get("_skip_tool")
            yield {"type": "llm_output", "payload": {"content": inputs["query"]}}
        finally:
            await rail.after_invoke(ctx)

    async def finish(session, succeeded):
        await finished.put(succeeded)

    worker = SubagentInstance(
        subagent_id=CHILD, subagent_type="general-purpose", display_name="general-purpose",
        role="worker", parent_session_id=PARENT, agent=SimpleNamespace(card=SimpleNamespace(id=CHILD), stream=stream),
        session_factory=lambda: SimpleNamespace(pre_run=AsyncMock()), running_semaphore=asyncio.Semaphore(1),
        on_turn_finished=finish,
    )
    first, first_cards = parent_turn()
    second, second_cards = parent_turn()
    await rail.before_invoke(first)
    await worker.start_worker()
    try:
        for call_id, turn, cards in [("first", first, first_cards), ("second", second, second_cards)]:
            if turn is second:
                await rail.before_invoke(second)
                await rail.after_invoke(first)
            await worker.enqueue(UserInputOp(query=call_id, task_id=call_id))
            card = await next_card(cards)
            assert card["session_id"] == PARENT and card["source"] == "subagent_tool_permission"
            assert card["agent_scope_id"] == worker.subagent_id
            assert f"{call_id}.txt" in card["questions"][0]["question"]
            assert worker.agent_status().kind == SubagentStatusKind.RUNNING
            assert not resolve_subagent_approval(
                session_id=PARENT, request_id=card["request_id"], channel_id="tui",
                params={"source": card["source"], "answers": [{"selected_options": ["allow_once"]}]},
            )
            answer(card, "allow_once")
            assert await asyncio.wait_for(finished.get(), 3)
            assert worker.agent_status().kind == SubagentStatusKind.COMPLETED
            assert worker.last_output == call_id
        assert first_cards.empty()
    finally:
        await worker.shutdown("test_finished")
        await rail.after_invoke(second)


async def test_parallel_calls_on_one_child_receive_independent_answers(rail):
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    first, second = tool_context("first"), tool_context("second")
    tasks = [asyncio.create_task(run_child(rail, ctx)) for ctx in (first, second)]
    first_card = await next_card(cards)
    assert "first.txt" in first_card["questions"][0]["question"]
    assert not tasks[1].done() and cards.empty()
    answer(first_card, "reject")
    second_card = await next_card(cards)
    assert "second.txt" in second_card["questions"][0]["question"]
    assert second_card["request_id"] != first_card["request_id"]
    answer(second_card, "allow_once")
    await asyncio.gather(*tasks)
    assert first.extra["_skip_tool"] and not second.extra.get("_skip_tool")


async def test_new_deny_wins_over_approval_and_cached_snapshot(rail):
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    ctx = tool_context("revoked")
    task = asyncio.create_task(run_child(rail, ctx))
    card = await next_card(cards)
    rail.replace_installed_global_permissions({**POLICY, "tools": {"read_file": "deny"}})
    answer(card, "allow_once")
    await task
    assert ctx.extra["_skip_tool"] and "[PERMISSION_DENIED]" in ctx.inputs.tool_result


@pytest.mark.parametrize("edition,run_policy,forbidden", [
    ("enterprise", None, "always_allow"), ("open", {"read_file": "ask"}, "session_allow"),
])
async def test_only_presented_scopes_can_be_approved(rail, monkeypatch, edition, run_policy, forbidden):
    monkeypatch.setattr(interrupts, "is_enterprise", lambda: edition == "enterprise")
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    ctx = tool_context("restricted")
    token = RUN_PERMISSIONS.set(run_policy)
    try:
        task = asyncio.create_task(run_child(rail, ctx))
    finally:
        RUN_PERMISSIONS.reset(token)
    card = await next_card(cards)
    values = [option["value"] for option in card["questions"][0]["options"]]
    assert values == (["allow_once", "session_allow", "reject"] if edition == "enterprise" else ["allow_once", "reject"])
    answer(card, forbidden)
    await task
    assert ctx.extra["_skip_tool"] and "[PERMISSION_REJECTED]" in ctx.inputs.tool_result


async def test_remember_unavailable_hides_remember_options_on_subagent_web_card(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(interrupts, "is_enterprise", lambda: False)
    token = TOOL_PERMISSION_CHANNEL_ID.set("web")
    try:
        subagent_rail = interrupts.build_permission_rail(
            {
                "permissions": {
                    "enabled": True,
                    "tools": {"bash": "ask"},
                    "defaults": {"*": "allow"},
                    "rules": [],
                }
            },
            session_id=PARENT,
            workspace_root=tmp_path,
        )
        turn, cards = parent_turn()
        await subagent_rail.before_invoke(turn)
        ctx = context(
            CHILD,
            "bash",
            {"command": "echo USR_A; echo USR_B"},
            call_id="compound-card",
        )
        task = asyncio.create_task(run_child(subagent_rail, ctx))
        card = await next_card(cards)
        assert [option["value"] for option in card["questions"][0]["options"]] == [
            "allow_once",
            "reject",
        ]
        answer(card, "allow_once")
        await task
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(token)


async def test_root_keeps_native_interrupt_and_closed_turn_cannot_receive_child_cards(rail):
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    with pytest.raises(AbortError) as exc:
        await rail.before_tool_call(context(PARENT, "read_file", {"file_path": "root.txt"}))
    assert exc.value.cause.request is not None
    await rail.after_invoke(turn)
    unrelated, other_cards = parent_turn("other_parent")
    await rail.before_invoke(unrelated)
    child = tool_context("closed")
    await run_child(rail, child)
    assert child.extra["_skip_tool"] and "[PERMISSION_DENIED]" in child.inputs.tool_result
    assert cards.empty() and other_cards.empty()


@pytest.mark.parametrize("overlapping_turn", [False, True])
async def test_parent_turn_end_withdraws_its_card_and_queued_call(rail, overlapping_turn):
    old, old_cards = parent_turn()
    new, new_cards = parent_turn()
    await rail.before_invoke(old)
    first, queued = tool_context("displayed"), tool_context("queued")
    waiting = asyncio.create_task(run_child(rail, first))
    card = await next_card(old_cards)
    queued_task = asyncio.create_task(run_child(rail, queued))
    await asyncio.sleep(0)
    if overlapping_turn:
        await rail.before_invoke(new)
        current = tool_context("current")
        current_task = asyncio.create_task(run_child(rail, current))
    await rail.after_invoke(old)
    expiry = old_cards.get_nowait().payload
    assert (expiry["event_type"], expiry["request_id"], expiry["reason"]) == (
        "chat.ask_user_question_expired", card["request_id"], "cancelled",
    )
    await asyncio.gather(waiting, queued_task)
    assert first.extra["_skip_tool"] and queued.extra["_skip_tool"] and old_cards.empty()
    assert not resolve_subagent_approval(session_id=PARENT, request_id=card["request_id"], params={})
    if overlapping_turn:
        current_card = await next_card(new_cards)
        answer(current_card, "allow_once")
        await current_task
        assert not current.extra.get("_skip_tool") and new_cards.empty()
        await rail.after_invoke(new)


async def test_closing_turn_withdraws_card_while_delivery_is_still_in_progress(rail):
    turn, cards = parent_turn()

    async def write_stream(event):
        await cards.put(event)
        if event.payload["event_type"] == "chat.ask_user_question":
            await asyncio.Event().wait()

    turn.session.write_stream = write_stream
    await rail.before_invoke(turn)
    ctx = tool_context("sending")
    waiting = asyncio.create_task(run_child(rail, ctx))
    card = await next_card(cards)
    await asyncio.wait_for(rail.after_invoke(turn), 2)
    expiry = cards.get_nowait().payload
    assert (expiry["request_id"], expiry["reason"]) == (card["request_id"], "cancelled")
    await waiting
    assert ctx.extra["_skip_tool"] and cards.empty()


@pytest.mark.parametrize("cancel_scope", [True, False])
async def test_cancelled_card_expires_and_next_call_can_proceed(rail, cancel_scope):
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    first_ctx = tool_context("withdrawn")
    first = asyncio.create_task(run_child(rail, first_ctx))
    card = await next_card(cards)
    second_ctx = tool_context("next")
    second = asyncio.create_task(run_child(rail, second_ctx))
    await asyncio.sleep(0)
    if cancel_scope:
        assert get_subagent_approval_registry().cancel_scope(PARENT, CHILD) == 1
        await first
        assert first_ctx.extra["_skip_tool"]
    else:
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    expiry = await next_card(cards)
    assert expiry["event_type"] == "chat.ask_user_question_expired"
    assert expiry["request_id"] == card["request_id"] and expiry["reason"] == "cancelled"
    if cancel_scope:
        await second
        assert second_ctx.extra["_skip_tool"] and cards.empty()
        second_ctx = tool_context("new-turn")
        second = asyncio.create_task(run_child(rail, second_ctx))
    next_request = await next_card(cards)
    assert not resolve_subagent_approval(session_id=PARENT, request_id=card["request_id"], params={})
    answer(next_request, "allow_once")
    await second
    assert not second_ctx.extra.get("_skip_tool")


@pytest.mark.parametrize("language,allow_label", [("cn", "本次允许"), ("en", "Allow once")])
async def test_displayed_labels_and_tool_arguments_reach_parent(rail, monkeypatch, language, allow_label):
    from jiuwenswarm.agents.harness.common.rails.permissions import subagent_approval

    monkeypatch.setattr(subagent_approval, "resolved_runtime_language", lambda: language)
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    ctx = context(CHILD, "read_file", {"file_path": "visible.txt", "password": "private-example-value"})
    task = asyncio.create_task(run_child(rail, ctx))
    card = await next_card(cards)
    question = card["questions"][0]
    assert question["options"][0]["label"] == allow_label
    assert "visible.txt" in question["question"] and "private-example-value" not in question["question"]
    answer(card, question["options"][0]["value"])
    await task
    assert not ctx.extra.get("_skip_tool")


async def test_acp_child_uses_its_host_confirmation(rail):
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    token = TOOL_PERMISSION_CHANNEL_ID.set("acp")
    try:
        ctx = tool_context("host")
        await run_child(rail, ctx)
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(token)
    assert cards.empty() and ctx.extra["_skip_tool"]


async def test_registered_tool_executes_once_after_approval(rail, tmp_path):
    from openjiuwen.core.foundation.tool import LocalFunction, ToolCard
    from openjiuwen.core.single_agent.ability_manager import AbilityManager
    from openjiuwen.core.single_agent.agent_callback_manager import AgentCallbackManager

    owner = "subagent-approval-tool-test"
    callbacks = AgentCallbackManager(owner)
    manager = AbilityManager(owner_id=owner)
    agent = SimpleNamespace(ability_manager=manager, agent_callback_manager=callbacks)
    output = tmp_path / "result.txt"

    def write_result() -> str:
        with output.open("a", encoding="utf-8") as target:
            target.write("done\n")
        return "recorded"

    tool = LocalFunction(card=ToolCard(
        id=owner, name="write_result", description="Record a test result",
        input_params={"type": "object", "properties": {}},
    ), func=write_result)
    manager.add_ability(tool.card, tool)
    rail.replace_installed_global_permissions({**POLICY, "tools": {"write_result": "ask"}})
    await callbacks.register_rail(rail, agent)
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    try:
        for action in ("reject", "allow_once"):
            ctx = context(CHILD, "write_result", {}, call_id=action)
            ctx.agent = agent
            with execution_subject_scope(SUBJECT):
                run = asyncio.create_task(manager.execute(ctx, ctx.inputs.tool_call, ctx.session))
            request = await next_card(cards)
            assert not output.exists() and not run.done()
            answer(request, action)
            results = await asyncio.wait_for(run, 3)
            if action == "reject":
                assert "[PERMISSION_REJECTED]" in str(results)
            else:
                assert results[0][0] == "recorded"
        assert output.read_text(encoding="utf-8") == "done\n"
    finally:
        await callbacks.clear()
        manager.remove("write_result")


@pytest.mark.parametrize("bound_channel,request_channel", [
    ("tui", ""), ("process_cli", ""), ("", ""), ("web", "tui"),
])
async def test_non_web_child_keeps_native_permission_interrupt(tmp_path, bound_channel, request_channel):
    rail = interrupts.build_permission_rail(
        {"permissions": POLICY}, session_id=PARENT, workspace_root=tmp_path, channel_id=bound_channel,
    )
    if bound_channel == "process_cli":
        rail.supports_permission_approval = True
    turn, cards = parent_turn()
    token = TOOL_PERMISSION_CHANNEL_ID.set(request_channel)
    try:
        await rail.before_invoke(turn)
        with pytest.raises(AbortError) as exc:
            await run_child(rail, tool_context("native"))
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(token)
    assert exc.value.cause.request is not None and cards.empty()


async def test_child_created_on_web_keeps_native_interrupt_during_tui_turn(rail):
    web_turn, web_cards = parent_turn()
    await rail.before_invoke(web_turn)
    await rail.after_invoke(web_turn)
    tui_turn, tui_cards = parent_turn()
    token = TOOL_PERMISSION_CHANNEL_ID.set("tui")
    try:
        await rail.before_invoke(tui_turn)
    finally:
        TOOL_PERMISSION_CHANNEL_ID.reset(token)

    with pytest.raises(AbortError):
        await run_child(rail, tool_context("old-web-worker"))
    assert web_cards.empty() and tui_cards.empty()


@pytest.mark.parametrize("channel_id", ["web", "tui", "process_cli", ""])
def test_personal_delegated_answer_routing(monkeypatch, channel_id):
    from jiuwenswarm.common.schema.agent import AgentRequest, ReqMethod
    from jiuwenswarm.runtime.service import AgentRuntime
    from jiuwenswarm.runtime.session import SessionWorkKind

    monkeypatch.setattr(interrupts, "is_enterprise", lambda: False)
    request = AgentRequest(
        request_id="reply", channel_id=channel_id, session_id=PARENT, req_method=ReqMethod.CHAT_ANSWER,
        params={"source": "subagent_tool_permission", "request_id": "subagent_tool_permission_1",
                "answers": [{"selected_options": ["allow_once"]}]},
    )
    assert interrupts.is_interrupt_resume_payload(request.params, channel_id) is (channel_id == "web")
    expected = SessionWorkKind.CONTROL_INPUT if channel_id == "web" else SessionWorkKind.CHAT_UNARY
    assert AgentRuntime.session_work_kind(request) is expected


async def test_timed_out_card_rejects_the_call_and_ignores_a_late_answer(rail, monkeypatch):
    registry = get_subagent_approval_registry()
    request = registry.request

    async def short_timeout(**params):
        params["timeout"] = 0.02
        return await request(**params)

    monkeypatch.setattr(registry, "request", short_timeout)
    turn, cards = parent_turn()
    await rail.before_invoke(turn)
    ctx = tool_context("timeout")
    waiting = asyncio.create_task(run_child(rail, ctx))
    card = await next_card(cards)
    expiry = await next_card(cards)
    await waiting
    assert expiry["request_id"] == card["request_id"] and expiry["reason"] == "timeout"
    assert ctx.extra["_skip_tool"] and "[PERMISSION_DENIED]" in ctx.inputs.tool_result
    assert not resolve_subagent_approval(session_id=PARENT, request_id=card["request_id"], params={})
