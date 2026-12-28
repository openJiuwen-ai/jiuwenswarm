# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Skill origin belongs to the dispatched tool, not to its arguments or permission."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.rail.base import ToolCallInputs

from jiuwenswarm.agents.harness.common.rails import tool_skill_source as source
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail


def _turn(session=None, query="new task", member=""):
    if session is None:
        data = {}
        session = SimpleNamespace(get_state=data.get, update_state=data.update, write_stream=AsyncMock())
    ctx = SimpleNamespace(session=session, inputs=SimpleNamespace(query=query), extra={}, exception=None)
    source.begin_turn(ctx, member)
    return ctx


def _tool(ctx, name="bash", call_id="step", **args):
    call = SimpleNamespace(name=name, id=call_id, arguments=args)
    inputs = ToolCallInputs(tool_name=name, tool_call=call, tool_args=args)
    return SimpleNamespace(session=ctx.session, extra=dict(ctx.extra), inputs=inputs, exception=None)


def _batch(ctx, *ids, member=""):
    calls = [SimpleNamespace(id=key) for key in ids]
    ctx.inputs = SimpleNamespace(response=SimpleNamespace(tool_calls=calls))
    source.capture_batch(ctx, member)


def _load(ctx, name, success=True, *, member=""):
    _batch(ctx, "load", member=member)
    load = _tool(ctx, "skill_tool", "load", skill_name=name)
    load.inputs.tool_result = SimpleNamespace(success=success)
    source.observe_load(load, member)


@pytest.mark.asyncio
async def test_source_frozen_before_dispatch_and_never_inferred_from_arguments():
    rail = JiuSwarmStreamEventRail()
    ctx = _turn()
    _load(ctx, "clock")
    _batch(ctx, "step", "load")
    step = _tool(ctx, command="date", source_skill="forged")
    other = _tool(ctx, "skill_tool", "load", skill_name="other")
    other.inputs.tool_result = SimpleNamespace(success=True)
    source.observe_load(other)
    await rail.before_tool_call(step)
    payload = ctx.session.write_stream.await_args_list[0].args[0].payload["tool_call"]
    assert payload["source_skill"] == "clock"
    assert payload["name"] == "bash"
    assert source.for_call(other) == ""
    _batch(ctx, "next")
    assert source.for_call(_tool(ctx, call_id="next")) == "other"
    _load(ctx, "missing", success=False)
    _batch(ctx, "step")
    assert source.for_call(_tool(ctx, source_skill="forged")) == ""


@pytest.mark.parametrize("name", ["todo_write", "request_a4p_intent_authorization", "skill_complete", "skill_tool"])
def test_control_tools_do_not_show_as_skill_steps(name):
    ctx = _turn()
    _load(ctx, "clock")
    _batch(ctx, "step")
    assert source.for_call(_tool(ctx, name)) == ""


def test_resume_matches_member_and_call_but_fresh_turn_does_not_inherit():
    ctx = _turn()
    _load(ctx, "clock")
    _batch(ctx, "step", "parallel")
    resume = _turn(ctx.session, InteractiveInput())
    assert source.for_call(_tool(resume, call_id="parallel")) == "clock"
    assert source.for_call(_tool(resume, call_id="unrelated")) == ""
    assert source.for_call(_tool(_turn(ctx.session, InteractiveInput(), "bob")), "bob") == ""

    source.observe_load(_tool(resume, "skill_complete"))
    _batch(resume, "step")
    assert source.for_call(_tool(resume)) == ""


@pytest.mark.parametrize("saved_skill", ["", "weather"])
def test_foreign_cache_never_overrides_member_session_or_mutates_peer(saved_skill):
    alice = _turn(member="alice")
    _load(alice, "clock", member="alice")
    _batch(alice, "step", member="alice")
    bob = _turn(member="bob")
    if saved_skill:
        _load(bob, saved_skill, member="bob")
        _batch(bob, "step", member="bob")

    # A shallow copy still shares the nested batch with the original member.
    bob.extra = dict(alice.extra)
    assert source.for_call(_tool(bob), "bob") == saved_skill
    _batch(bob, "next", member="bob")
    assert source.for_call(_tool(bob, call_id="next"), "bob") == saved_skill
    assert source.for_call(_tool(alice), "alice") == "clock"


def test_step_grant_retirement_suppresses_fallback_even_if_the_skill_was_loaded():
    ctx = _turn()
    _load(ctx, "clock")
    ctx.extra[source.VERIFIED_STEP_SOURCE] = ""
    _batch(ctx, "step")
    assert source.for_call(_tool(ctx)) == ""
    _batch(ctx, "step")
    assert source.for_call(_tool(ctx)) == ""


def test_denied_load_and_new_turn_do_not_reuse_previous_approval():
    ctx = _turn()
    _load(ctx, "clock")
    _batch(ctx, "step")
    denied = _tool(ctx, "skill_tool", "load", skill_name="blocked")
    denied.inputs.tool_msg = SimpleNamespace(content="Permission denied")
    source.observe_load(denied)
    _batch(ctx, "step")
    assert source.for_call(_tool(ctx)) == ""
    _load(ctx, "clock")
    _batch(ctx, "step")
    _turn(ctx.session)
    assert source.for_call(_tool(_turn(ctx.session, InteractiveInput()))) == ""


def test_reading_support_files_preserves_a_real_load_but_cannot_create_one():
    ctx = _turn()
    for expected in ("", "clock"):
        if expected:
            _load(ctx, "clock")
        _batch(ctx, "manifest")
        read = _tool(ctx, "skill_tool", "manifest", skill_name="clock", relative_file_path="skill_permissions.json")
        read.inputs.tool_result = SimpleNamespace(success=True)
        source.observe_load(read)
        _batch(ctx, "step")
        resumed = _turn(ctx.session, InteractiveInput()) if expected else ctx
        assert source.for_call(_tool(resumed)) == expected


def test_approval_resume_has_a_fresh_inner_context_for_both_load_and_dispatch():
    outer = _turn()
    load = _tool(outer, "skill_tool", "load", skill_name="clock")
    load.extra = {}
    load.inputs.tool_result = SimpleNamespace(success=True)
    source.observe_load(load)
    model = SimpleNamespace(session=outer.session, extra={}, exception=None)
    _batch(model, "step")
    resumed = _turn(outer.session, InteractiveInput())
    call = _tool(resumed)
    call.extra = {}
    assert source.for_call(call) == "clock"
    _turn(outer.session)
    call.extra = {}
    assert source.for_call(call) == ""
