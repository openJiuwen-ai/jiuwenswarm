# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Explicit Skill selections survive the actual Host and SDK input boundary."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import openjiuwen.symphony as core_symphony
from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.deep_agent import DeepAgent

from jiuwenswarm.agents.harness.common.rails.symphony import SymphonyOrchestrationRail, orchestration_rail
from jiuwenswarm.agents.harness.common.tools import symphony_toolkits as toolkit
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.runtime.symphony import service
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from tests.unit_tests.agentserver.test_skillpack_direct_route import (
    _config, _model_ctx, _ordinary_result, _pack, _router, _tool_ctx,
)
from tests.unit_tests.symphony import test_experience_routing as routing_fixtures

routing_host = routing_fixtures.host


PACK = "weekly-release-pack"
TASK = "Write release notes and check risk"


@pytest.fixture
def prepare_route(monkeypatch):
    prepare = AsyncMock(return_value=_ordinary_result())
    monkeypatch.setattr(orchestration_rail, "prepare_experience_route", prepare)
    return prepare


def _request_context(monkeypatch, params, *, session=None, metadata=None):
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda config: "disabled")
    inputs, _, _ = interface_module.JiuWenSwarm().build_inputs(AgentRequest(
        request_id="picker-request", channel_id="web", session_id="picker-session",
        params=params, metadata=metadata,
    ))
    normalized = DeepAgent._normalize_inputs(None, inputs)
    return AgentCallbackContext(
        agent=SimpleNamespace(card=SimpleNamespace(id="picker-agent")),
        session=session or Session(session_id="picker-session"),
        inputs=normalized,
    )


async def _route(rail, outer):
    await rail.before_invoke(outer)
    model = _model_ctx(outer)
    await rail.before_model_call(model)
    return rail._outer_states[id(outer)].pack_route, model


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("selector", ["picker", "slash"])
async def test_host_explicit_pack_skips_recommendation_but_keeps_live_guards(
    monkeypatch, enabled, selector, prepare_route,
):
    params = {"query": TASK, "skills": [PACK]} if selector == "picker" else {
        "query": f"/skills use {PACK}, {TASK}",
    }
    outer = _request_context(monkeypatch, params)
    router, snapshot = _router()
    rail = SymphonyOrchestrationRail(config_base=_config(enabled), skillpack_router=router)
    route, model = await _route(rail, outer)

    assert route is not None and route.token is not None
    assert route.token.pack_id == PACK
    assert route.token.source == "explicit_picker"
    prepare_route.assert_not_awaited()
    assert not any(tool["name"].startswith("symphony_") for tool in model.inputs.tools)

    member = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(member)
    assert member.inputs.tool_result["reason"] == "skillpack_root_required"
    root = _tool_ctx(outer, "skill_tool", {"skill_name": PACK})
    await rail.before_tool_call(root)
    assert root.inputs.tool_result is None
    snapshot["inventory_revision"] = "changed-after-user-selection"
    snapshot["skills"][0]["validation_revision"] = "changed-pack-after-user-selection"
    changed = _tool_ctx(outer, "skill_tool", {"skill_name": PACK})
    await rail.before_tool_call(changed)
    assert changed.inputs.tool_result["reason"] == "skillpack_state_changed"


@pytest.mark.asyncio
@pytest.mark.parametrize("skills", [["release-note"], ["release-note", "risk-check"]])
async def test_host_explicit_ordinary_skills_do_not_offer_another_pack(monkeypatch, skills, prepare_route):
    outer = _request_context(monkeypatch, {"query": TASK, "skills": skills})
    router, _ = _router()
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    route, model = await _route(rail, outer)

    assert route is None
    prepare_route.assert_not_awaited()
    assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_host_explicit_disabled_pack_is_not_silently_recomposed(monkeypatch, enabled, prepare_route):
    outer = _request_context(monkeypatch, {"query": TASK, "skills": [PACK]})
    router, snapshot = _router()
    snapshot["skills"][0]["enabled"] = False
    rail = SymphonyOrchestrationRail(config_base=_config(enabled), skillpack_router=router)
    route, model = await _route(rail, outer)

    assert route is not None and route.blocked
    assert route.token is None
    prepare_route.assert_not_awaited()
    assert model.inputs.tools == []


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    TASK,
    f"Tell me about {PACK}",
    f"The document contains /skills use {PACK}, {TASK}",
    f"/skills use {PACK}",
])
async def test_host_mentions_are_not_explicit_pack_authority(monkeypatch, query, prepare_route):
    outer = _request_context(monkeypatch, {"query": query})
    router, _ = _router()
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    route, _ = await _route(rail, outer)

    assert outer.inputs.run_context.extra.get("skills", []) == []
    assert route is None
    prepare_route.assert_awaited_once()
    assert prepare_route.await_args.kwargs["query"] == query


@pytest.mark.parametrize("skills,expected", [
    ([" release-note ", "", None, 7], ["release-note"]),
    ([], []),
    ("weekly-release-pack", []),
    (None, []),
])
def test_host_selection_overwrites_nested_context_without_mutation(monkeypatch, skills, expected):
    run = {"kind": "heartbeat", "context": {"extra": {"skills": [PACK], "existing": "kept"}}}
    original = copy.deepcopy(run)
    outer = _request_context(monkeypatch, {"query": TASK, "skills": skills, "run": run})

    assert outer.inputs.run_context.extra["skills"] == expected
    assert outer.inputs.run_context.extra["existing"] == "kept"
    assert run == original


def test_host_picker_precedes_text_selector(monkeypatch):
    outer = _request_context(monkeypatch, {
        "query": f"/skills use {PACK}, {TASK}", "skills": ["release-note"],
    })
    assert outer.inputs.run_context.extra["skills"] == ["release-note"]


def test_cross_session_message_cannot_select_a_pack(monkeypatch):
    outer = _request_context(monkeypatch, {
        "query": f"/skills use {PACK}, {TASK}", "skills": [PACK],
        "run": {"context": {"extra": {"skills": [PACK]}}},
    }, metadata={"_jiuwenswarm_cross_session": {
        "message_id": "synthetic-message", "source_session_id": "source-session",
    }})
    assert outer.inputs.run_context.extra["skills"] == []


@pytest.mark.asyncio
async def test_selection_survives_same_request_interrupt_but_not_next_message(monkeypatch, prepare_route):
    session = Session(session_id="picker-session")
    router, _ = _router()
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    first = _request_context(monkeypatch, {"query": TASK, "skills": [PACK]}, session=session)
    selected, _ = await _route(rail, first)
    assert selected is not None and selected.token is not None
    first.inputs.result = {"result_type": "interrupt", "component_ids": ["output-question"]}
    await rail.after_invoke(first)

    answer = InteractiveInput()
    answer.update("output-question", {"answers": {"Output path?": "report.md"}})
    resumed = _request_context(monkeypatch, {"query": answer}, session=session)
    assert resumed.inputs.run_context.extra["skills"] == []
    resumed_route, _ = await _route(rail, resumed)
    assert resumed_route is selected
    assert resumed_route.token.source == "explicit_picker"
    prepare_route.assert_not_awaited()
    resumed.inputs.result = {"result_type": "answer", "output": "done"}
    await rail.after_invoke(resumed)

    followup = _request_context(monkeypatch, {"query": "Read the report"}, session=session)
    next_route, _ = await _route(rail, followup)
    assert followup.inputs.run_context.extra["skills"] == []
    assert next_route is None
    prepare_route.assert_awaited_once()
    assert prepare_route.await_args.kwargs["query"] == "Read the report"


@pytest.mark.skipif(not hasattr(core_symphony, "PreparedRoute"), reason="SDK lacks deferred planning")
@pytest.mark.asyncio
@pytest.mark.parametrize("reuse,resume", [(True, False), (False, False), (False, True)])
async def test_real_web_message_routes_once_through_rail_toolkit_and_core(monkeypatch, routing_host, reuse, resume):
    """The web envelope and the raw task passed to compose must share the same request decision."""
    query = "Write a release report and check the risk" if reuse else "Draft release notes only"
    outer = _request_context(monkeypatch, {"query": query})
    outer.agent.configured_rails = routing_host.ctx.agent.configured_rails
    outer.agent.ability_manager = routing_host.ctx.agent.ability_manager
    pack = _pack("release-pack")
    pack["members"] = ["writer", "reviewer"]
    router, _ = _router(pack)
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    monkeypatch.setattr(toolkit.LLMConfig, "from_model", lambda _: routing_host.selected)
    requests = []

    async def invoke(messages, **kwargs):
        requests.append(json.loads(messages[-1]["content"]))
        choice = (
            {"strategy": "compose_experience", "experience_id": "release-pack"} if reuse
            else {"strategy": "single_capability", "skill_ids": ["writer"]}
        )
        return SimpleNamespace(content=json.dumps({**choice, "reason": "Matches the requested deliverable"}))

    monkeypatch.setattr(service, "model_from_config", lambda _: SimpleNamespace(invoke=invoke))
    graph_status = AsyncMock(side_effect=AssertionError("These routes do not need a fresh graph"))
    monkeypatch.setattr(routing_host.service, "graph_status", graph_status)
    route, model = await _route(rail, outer)
    assert [item["query"] for item in requests] == [query]
    assert [item["id"] for item in requests[0]["context"]["experiences"]] == ["release-pack"]
    if reuse:
        assert route.token.pack_id == "release-pack"
        assert not route.question
        assert not any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
        root = _tool_ctx(outer, "skill_tool", {"skill_name": "release-pack"})
        await rail.before_tool_call(root)
        assert root.inputs.tool_result is None
    else:
        assert route is None
        tools = toolkit.SymphonyToolkit(routing_host.service, llm_config_provider=lambda: routing_host.selected)
        compose = next(tool for tool in tools.get_tools() if tool.card.name == "symphony_compose_graph")
        arguments = {"query": query}
        if resume:
            ask = _tool_ctx(outer, "ask_user", {"query": "What output format?"})
            await rail.before_tool_call(ask)
            assert ask.inputs.tool_result is None
            outer.inputs.result = {"result_type": "interrupt", "component_ids": ["format-question"]}
            await rail.after_invoke(outer)
            answer = InteractiveInput()
            answer.update("format-question", {"answers": {"What output format?": "Markdown"}})
            resumed = _request_context(monkeypatch, {"query": answer}, session=outer.session)
            resumed.agent = outer.agent
            await _route(rail, resumed)
            outer = resumed
            arguments["inputs"] = [{"name": "format", "kind": "text", "value": "Markdown"}]
        callback = _tool_ctx(outer, compose.card.name, arguments)
        await rail.before_tool_call(callback)
        reply = await compose.invoke(callback.inputs.tool_args, _tool_callback_context=callback)
        assert reply == {"success": True}
        callback.inputs.tool_result = reply
        await rail.after_tool_call(callback)
    assert [item["operation"] for item in requests] == ["task_routing"]
    graph_status.assert_not_awaited()
