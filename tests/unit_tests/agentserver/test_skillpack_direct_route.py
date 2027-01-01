"""Automatic experience reuse and explicit SkillPack selection share live execution guards."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from openjiuwen.core.common import RunContext
from openjiuwen.core.foundation.llm import AssistantMessage, ToolCall, UsageMetadata
from openjiuwen.core.foundation.tool import LocalFunction, ToolCard, ToolExposure
from openjiuwen.core.foundation.tool.schema import ToolOutput
from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.single_agent.interrupt.exception import ToolInterruptException
from openjiuwen.core.single_agent.interrupt.response import InterruptRequest
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs, ToolCallInputs
from openjiuwen.harness import create_deep_agent
from openjiuwen.harness.prompts import SystemPromptBuilder

from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserRail
from jiuwenswarm.agents.harness.common.rails.ask_user_contract import build_ask_user_interactive_input
from jiuwenswarm.agents.harness.common.rails.symphony import SymphonyOrchestrationRail, orchestration_rail
from jiuwenswarm.agents.harness.common.rails.symphony.skillpack_route import (
    COMPOSE_CHOICE, PackRoute, ROUTING_SECTIONS, SkillPackRouter, direct_route_mode,
)
from tests.unit_tests.agentserver.test_symphony_orchestration_interactions import (
    _call, _inputs, _outer_ctx, _RuntimeModel, _ScriptedClient, _tool,
)


_MIXED = ["weekly-release-pack", "release-note"]


def _experience_result(identifier: str = "weekly-release-pack") -> dict[str, Any]:
    return {
        "success": True,
        "execution_route": {
            "strategy": "compose_experience", "experience_id": identifier, "requires_planning": False,
            "reason": "The installed workflow covers both requested outputs.",
        },
    }


def _ordinary_result() -> dict[str, Any]:
    return {
        "success": True,
        "execution_route": {"strategy": "direct_answer", "requires_planning": False, "reason": "Read only"},
        "_prepared_route": object(),
    }


@pytest.fixture(autouse=True)
def prepare_route(monkeypatch):
    prepare = AsyncMock(return_value=_experience_result())
    monkeypatch.setattr(orchestration_rail, "prepare_experience_route", prepare)
    return prepare


def _pack(name: str = "weekly-release-pack") -> dict[str, Any]:
    return {
        "id": name, "skill_type": "skillpack", "enabled": True,
        "validation_revision": f"{name}-revision-1",
        "members": ["release-note", "risk-check"], "blocked_members": [],
        "routing": {key: f"{key}: release note and risk report" for key in ROUTING_SECTIONS},
    }


def _router(*packs: dict[str, Any], skill_root: Path | None = None) -> tuple[SkillPackRouter, dict[str, Any]]:
    snapshot = {"inventory_revision": "revision-1", "skills": list(packs or [_pack()])}
    names = {name for item in snapshot["skills"] for name in (item["id"], *item["members"])}
    skills = [SimpleNamespace(name=name, description="test") for name in sorted(names)]
    if skill_root is not None:
        from openjiuwen.core.single_agent.skills.skill_manager import Skill
        from tests.unit_tests.agentserver.test_skillpack_backend import _write_pack, _write_skill

        for item in snapshot["skills"]:
            root = skill_root / item["id"]
            if item.get("skill_type") == "skillpack":
                _write_pack(root, name=item["id"], members=tuple(item["members"]))
                document = root / "SKILL.md"
                text = document.read_text(encoding="utf-8")
                text = text.replace("description: complete demo workflow", "description: " + item.get("description", "complete demo workflow"))
                document.write_text(text + "\n" + item.get("content", ""), encoding="utf-8")
                for member in item["members"]:
                    _write_skill(skill_root / member, member)
            else:
                _write_skill(root, item["id"])
        skills = [Skill(name=root.name, description="test", directory=root) for root in skill_root.iterdir()]
    environment = SimpleNamespace(
        directory=SimpleNamespace(scoped_records=lambda paths: ["records"]),
        search_content=lambda records, query, **kwargs: tuple(item["id"] for item in snapshot["skills"]),
    )
    router = SkillPackRouter(
        manager=lambda: SimpleNamespace(skillpack_inventory_snapshot=lambda **kwargs: copy.deepcopy(snapshot)),
        toolkit=lambda: SimpleNamespace(environment=environment), model=lambda: None,
        skills_for_session=lambda session: skills,
    )
    return router, snapshot


def _config(enabled: bool = True):
    return {"symphony": {"orchestration": {"experience": {"enabled": enabled}}}}


async def _active(
    selected: list[str] | None = None, *, enabled: bool = True, automatic_skillpack_enabled=None,
    session: Session | None = None,
):
    router, snapshot = _router()
    rail = SymphonyOrchestrationRail(
        config_base=_config(enabled), skillpack_router=router,
        automatic_skillpack_enabled=automatic_skillpack_enabled,
    )
    outer = _outer_ctx("Write release notes and check risk", run_context=RunContext(extra={
        "capture_mode": "agent", "member_id": "owner-1", "skills": selected or [],
    }))
    if session is not None:
        outer.session = session
    await rail.before_invoke(outer)
    model = _model_ctx(outer)
    await rail.before_model_call(model)
    return rail, router, snapshot, outer, model


def _model_ctx(outer):
    tool_names = ("symphony_compose_graph", "symphony_refresh_graph", "skill_tool", "ask_user", "write_file")
    return AgentCallbackContext(
        agent=outer.agent, session=outer.session, extra={"run_context": outer.inputs.run_context},
        inputs=ModelCallInputs(tools=[{"name": name} for name in tool_names]),
    )


def _tool_ctx(outer, name: str, args: dict[str, Any]):
    return AgentCallbackContext(
        agent=outer.agent, session=outer.session, extra={"run_context": outer.inputs.run_context},
        inputs=ToolCallInputs(tool_name=name, tool_args=args, tool_call=ToolCall(
            id="call-1", name=name, type="function", arguments=json.dumps(args),
        )),
    )


@pytest.mark.parametrize("legacy_mode", ["off", "confirm", "shadow", "invalid"])
def test_route_mode_uses_discovery_setting_not_legacy_env(monkeypatch, legacy_mode):
    monkeypatch.setenv("SKILLPACK_DIRECT_ROUTE_MODE", legacy_mode)
    monkeypatch.setenv("SKILLPACK_PRODUCTIZATION_ENABLED", "false")
    assert direct_route_mode(None) == "off"
    assert direct_route_mode(_config()) == "auto"
    assert direct_route_mode(_config(False)) == "off"
    assert direct_route_mode({"skillpack": {"direct_route_mode": "confirm"}}) == "off"


@pytest.mark.asyncio
async def test_disabled_discovery_keeps_manual_safe_direct_route(prepare_route):
    rail, _, _, outer, model = await _active(["weekly-release-pack"], enabled=False)
    route = rail._outer_states[id(outer)].pack_route
    assert route.token.source == "explicit_picker"
    prepare_route.assert_not_awaited()
    assert not any("symphony" in tool["name"] for tool in model.inputs.tools)
    member = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(member)
    assert member.inputs.tool_result["reason"] == "skillpack_root_required"


@pytest.mark.asyncio
async def test_disabled_discovery_does_not_search_or_route(prepare_route):
    router, _ = _router()
    router.snapshot = AsyncMock(side_effect=AssertionError("automatic discovery must be off"))
    assert await router.choose("task", [], mode="off") is None
    router.snapshot.assert_not_called()
    prepare_route.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_error", [False, True])
async def test_disabling_discovery_during_decision_falls_back_once(prepare_route, read_error):
    router, _ = _router()
    config = _config()

    async def decide(ctx, *, experiences, **kwargs):
        if experiences:
            config["symphony"]["orchestration"]["experience"]["enabled"] = False
            return _experience_result()
        return _ordinary_result()

    def current_config():
        if read_error and not config["symphony"]["orchestration"]["experience"]["enabled"]:
            raise OSError("settings temporarily unavailable")
        return config["symphony"]["orchestration"]["experience"]["enabled"]

    prepare_route.side_effect = decide
    rail = SymphonyOrchestrationRail(
        config_base=lambda: config, skillpack_router=router, automatic_skillpack_enabled=current_config,
    )
    outer = _outer_ctx("Write release notes and check risk", run_context=RunContext(extra={
        "capture_mode": "agent", "member_id": "owner-1",
    }))
    await rail.before_invoke(outer)
    model = _model_ctx(outer)
    await rail.before_model_call(model)
    assert rail._outer_states[id(outer)].pack_route is None
    assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
    assert prepare_route.await_count == 2
    assert prepare_route.await_args.kwargs["experiences"] == []
    assert prepare_route.await_args.kwargs["reconsiderations"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_manual_unhealthy_pack_is_not_silently_recomposed(enabled):
    pack = _pack()
    pack["blocked_members"] = ["risk-check"]
    router, _ = _router(pack)
    route = await router.choose("task", [pack["id"]], mode=direct_route_mode(_config(enabled)))
    assert route.blocked
    assert route.token is None


@pytest.mark.asyncio
async def test_confirmed_execution_survives_discovery_switch_off():
    rail, _, _, outer, _ = await _active(["weekly-release-pack"])
    rail._config_base = _config(False)
    root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(root)
    assert root.inputs.tool_result is None
    root.inputs.tool_result = {"success": True}
    await rail.after_tool_call(root)
    member = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(member)
    assert member.inputs.tool_result is None
    compose = _tool_ctx(outer, "symphony_compose_graph", {})
    await rail.before_tool_call(compose)
    assert compose.inputs.tool_result["reason"] == "skillpack_recomposition_forbidden"


@pytest.mark.asyncio
@pytest.mark.parametrize("read_error", [False, True])
async def test_manual_mixed_selection_survives_live_switch_change(read_error, prepare_route):
    persisted_enabled = True

    def read_switch():
        if not persisted_enabled and read_error:
            raise OSError("settings temporarily unavailable")
        return persisted_enabled

    rail, _, _, outer, _ = await _active(_MIXED, automatic_skillpack_enabled=read_switch)
    state = rail._outer_states[id(outer)]
    route = state.pack_route
    route.ask_args()
    persisted_enabled = False
    assert direct_route_mode(rail._resolve_config_base()) == "auto"
    await rail._resume_pack_choice(state, {"call": {"answers": {route.question: "使用 weekly-release-pack"}}})
    assert route.token.source == "explicit_picker"
    prepare_route.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("read_error", [False, True])
async def test_live_switch_read_failure_or_off_preserves_started_auto_execution(read_error, prepare_route):
    persisted_enabled = True

    def read_switch():
        if not persisted_enabled and read_error:
            raise OSError("settings temporarily unavailable")
        return persisted_enabled

    rail, _, _, outer, _ = await _active(automatic_skillpack_enabled=read_switch)
    state = rail._outer_states[id(outer)]
    assert state.pack_route.token.source == "compose_experience"
    root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(root)
    assert root.inputs.tool_result is None
    root.inputs.tool_result = {"success": True}
    await rail.after_tool_call(root)
    persisted_enabled = False
    member = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(member)
    assert member.inputs.tool_result is None
    assert not state.pack_route.blocked
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_live_switch_read_error_disables_only_automatic_discovery(manual, prepare_route):
    def read_switch():
        raise OSError("settings temporarily unavailable")

    selected = ["weekly-release-pack"] if manual else []
    rail, _, _, outer, _ = await _active(selected, automatic_skillpack_enabled=read_switch)
    route = rail._outer_states[id(outer)].pack_route
    if manual:
        assert route.token.source == "explicit_picker"
    else:
        assert route is None
    prepare_route.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disabled", "revision", "member", "hidden"])
async def test_automatic_selection_revalidates_snapshot_and_reroutes_without_experiences(prepare_route, change):
    router, inventory = _router(_pack(), _pack("other-pack"))
    before = inventory["skills"][0]
    ordinary = _ordinary_result()

    async def decide(ctx, *, experiences, **kwargs):
        if not experiences:
            return ordinary
        if change == "disabled":
            before["enabled"] = False
        elif change == "revision":
            before["validation_revision"] = "revision-2"
        elif change == "member":
            before["blocked_members"] = ["risk-check"]
        else:
            router.skills_for_session = lambda session: []
        return _experience_result()

    prepare_route.side_effect = decide
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    outer = _outer_ctx("Write release notes and check risk")
    await rail.before_invoke(outer)
    for _ in range(2):
        model = _model_ctx(outer)
        await rail.before_model_call(model)
        assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
    state = rail._outer_states[id(outer)]
    assert state.pack_route is None
    assert state.prepared_route is ordinary["_prepared_route"]
    first, fallback = prepare_route.await_args_list
    assert len(first.kwargs["experiences"]) == 2
    assert fallback.kwargs["experiences"] == []
    assert fallback.kwargs["request_id"] == first.kwargs["request_id"]
    assert fallback.kwargs["reconsiderations"] == 1


@pytest.mark.asyncio
async def test_pending_manual_offer_can_still_decline_after_switch_off():
    rail, _, _, outer, _ = await _active(_MIXED)
    state = rail._outer_states[id(outer)]
    route = state.pack_route
    route.ask_args()
    rail._config_base = _config(False)
    await rail._resume_pack_choice(state, {"call": {"answers": {route.question: COMPOSE_CHOICE}}})
    assert route.declined
    assert state.pack_route is None


@pytest.mark.asyncio
async def test_filter_live_types_health_and_required_sections():
    disabled = _pack("disabled")
    disabled["enabled"] = False
    broken = _pack("broken")
    broken["blocked_members"] = ["risk-check"]
    ordinary = _pack("ordinary")
    ordinary["skill_type"] = "skill"
    missing = _pack("missing-section")
    missing["routing"].pop("do_not_use")
    router, _ = _router(_pack(), disabled, broken, ordinary, missing)
    route = await router.choose("release and risk", [], mode="auto")
    assert [item["id"] for item in route.candidates] == ["weekly-release-pack"]
    assert route.token is None


@pytest.mark.asyncio
async def test_explicit_pack_and_mixed_picker_have_different_confirmation(prepare_route):
    router, _ = _router()
    direct = await router.choose("task", ["weekly-release-pack"], mode="auto")
    assert direct.token.source == "explicit_picker"
    mixed = await router.choose("task", ["weekly-release-pack", "other"], mode="auto")
    assert mixed.token is None
    assert mixed.ask_args()["questions"][0]["options"][-1]["label"] == COMPOSE_CHOICE
    prepare_route.assert_not_awaited()


@pytest.mark.parametrize("changed", [
    {"id": None}, {"id": ""}, {"id": []}, {"skill_type": "swarm_skill"},
    {"enabled": 1}, {"blocked_members": ["risk-check"]},
    {"members": None}, {"members": "release-note"}, {"members": []},
    {"members": ["release-note"]}, {"members": ["release-note", ""]},
    {"members": ["release-note", {}]}, {"members": ["release-note", "release-note"]},
])
def test_eligibility_rejects_malformed_or_unhealthy_facts(changed):
    candidate = _pack()
    candidate.update(changed)
    snapshot = {"skills": [None, candidate, _pack("healthy-pack")]}
    assert list(SkillPackRouter.eligible(snapshot)) == ["healthy-pack"]


@pytest.mark.asyncio
async def test_shadow_and_inventory_failure_leave_composer_available(prepare_route):
    router, _ = _router()
    assert await router.choose("task", [], mode="shadow") is None
    router.snapshot = AsyncMock(side_effect=RuntimeError("inventory unavailable"))
    assert await router.choose("task", [], mode="auto") is None
    prepare_route.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    {"success": False},
    {"execution_route": {"strategy": "compose_experience", "experience_id": "weekly-release-pack"}},
    _experience_result("unlisted"),
    _experience_result("release-note"),
    _experience_result(""),
    {"execution_route": {**_experience_result()["execution_route"], "request_id": "some-other-call"}},
    {"execution_route": {**_experience_result()["execution_route"], "requires_planning": True}},
    {"execution_route": {"strategy": "single_capability", "skill_ids": ["release-note"]}},
    _ordinary_result(),
    None,
])
async def test_incomplete_unlisted_or_ordinary_decision_does_not_activate_pack(prepare_route, result):
    prepare_route.return_value = result
    rail, _, _, outer, model = await _active()
    assert rail._outer_states[id(outer)].pack_route is None
    assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
async def test_recall_limits_candidates_and_sends_only_routing_metadata_to_core(prepare_route):
    packs = [_pack(f"pack-{i}") for i in range(16)]
    packs[0]["enabled"] = False
    packs[1]["routing"].pop("required_inputs")
    packs[2]["content"] = "DO NOT DISCLOSE EXECUTION INSTRUCTIONS"
    router, _ = _router(*packs)
    prepare_route.return_value = _experience_result("pack-13")
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    outer = _outer_ctx("Write release notes and check risk")
    await rail.before_invoke(outer)
    await asyncio.gather(*(rail.before_model_call(_model_ctx(outer)) for _ in range(2)))
    prepare_route.assert_awaited_once()
    request = prepare_route.await_args.kwargs
    assert request["query"] == outer.inputs.query
    experiences = request["experiences"]
    assert [item["id"] for item in experiences] == [f"pack-{i}" for i in range(2, 14)]
    assert set(experiences[0]) == {"id", "description", "members", *ROUTING_SECTIONS}
    assert "DO NOT DISCLOSE" not in json.dumps(experiences)
    selected = rail._outer_states[id(outer)].pack_route
    assert selected.token.pack_id == "pack-13"
    assert selected.token.source == "compose_experience"
    assert not selected.question


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["empty", "hidden_member", "missing_metadata", "team"])
async def test_no_eligible_experience_skips_preflight(kind, prepare_route):
    router, snapshot = _router()
    if kind == "empty":
        snapshot["skills"].clear()
    elif kind == "hidden_member":
        router.skills_for_session = lambda session: [SimpleNamespace(name="weekly-release-pack")]
    elif kind == "missing_metadata":
        snapshot["skills"][0]["routing"].clear()
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    outer = _outer_ctx("Write release notes and check risk", mode="team" if kind == "team" else "agent")
    await rail.before_invoke(outer)
    model = _model_ctx(outer)
    await rail.before_model_call(model)
    prepare_route.assert_not_awaited()
    assert rail._outer_states[id(outer)].pack_route is None
    assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)


@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["capability_workflow", "multi_expert"])
async def test_prepared_graph_guidance_keeps_the_original_candidate_scope(prepare_route, strategy, monkeypatch):
    monkeypatch.setattr(orchestration_rail, "resolved_runtime_language", lambda: "en")
    prepared = _ordinary_result()
    prepared["execution_route"].update(strategy=strategy, requires_planning=True)
    prepare_route.return_value = prepared
    rail, _, _, outer, _ = await _active()
    rail.system_prompt_builder = SystemPromptBuilder()
    await rail.before_model_call(_model_ctx(outer))
    guidance = " ".join(rail.system_prompt_builder.build().split())
    assert "call symphony_compose_graph with type=auto and the exact original task" in guidance
    assert "omit `candidate_ids` unless the user explicitly restricts the candidates or the task changes" in guidance
    assert "Pass the selected exact Skill IDs as `candidate_ids`" not in guidance
    assert "When composition is required, pass only the selected exact capability IDs" not in guidance
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_automatic_route_and_failure_follow_turn_language(monkeypatch, language):
    monkeypatch.setattr(orchestration_rail, "resolved_runtime_language", lambda: language)
    monkeypatch.setattr(
        "jiuwenswarm.common.i18n.resolved_turn_language", lambda: language,
    )
    rail, _, _, outer, _ = await _active()
    rail.system_prompt_builder = SystemPromptBuilder(language=language)
    await rail.before_model_call(_model_ctx(outer))
    guidance = rail.system_prompt_builder.build()
    assert ("无需询问用户" if language == "cn" else "Do not ask the user") in guidance
    assert "compose_experience" in guidance and "weekly-release-pack" in guidance
    root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(root)
    root.inputs.tool_result = {"success": False}
    await rail.after_tool_call(root)
    stop = _model_ctx(outer)
    await rail.before_model_call(stop)
    output = stop.consume_force_finish().result["output"]
    assert ("技能包执行失败" if language == "cn" else "SkillPack execution stopped") in output
    assert "skillpack_execution_failed" in output and "weekly-release-pack" in output


@pytest.mark.asyncio
async def test_prepared_graph_guidance_uses_chinese_with_protocol_fields(prepare_route, monkeypatch):
    monkeypatch.setattr(orchestration_rail, "resolved_runtime_language", lambda: "cn")
    prepared = _ordinary_result()
    prepared["execution_route"].update(strategy="multi_expert", requires_planning=True)
    prepare_route.return_value = prepared
    rail, _, _, outer, _ = await _active()
    rail.system_prompt_builder = SystemPromptBuilder(language="cn")
    await rail.before_model_call(_model_ctx(outer))
    guidance = rail.system_prompt_builder.build()
    assert "已选择执行策略" in guidance and "multi_expert" in guidance
    assert "完整的用户任务原文" in guidance and "省略 `candidate_ids`" in guidance
    assert "type=auto" in guidance and "`inputs`" in guidance


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["auto", "skill", "expert"])
async def test_prepared_ordinary_decision_is_request_local_and_only_used_for_auto(kind, prepare_route):
    prepared = _ordinary_result()
    prepared["execution_route"].update(strategy="multi_expert", requires_planning=True)
    prepare_route.return_value = prepared
    rail, _, _, outer, _ = await _active()
    await rail.before_model_call(_model_ctx(outer))
    compose = _tool_ctx(outer, "symphony_compose_graph", {"query": outer.inputs.query, "type": kind})
    await rail.before_tool_call(compose)
    if kind == "auto":
        assert compose._symphony_prepared_route is prepared["_prepared_route"]
        assert compose._symphony_route_request_id == prepare_route.await_args.kwargs["request_id"]
    else:
        assert getattr(compose, "_symphony_prepared_route", None) is None
    assert set(compose.inputs.tool_args) == {"type", "query"}
    await rail.after_tool_call(compose)
    prepare_route.assert_awaited_once()
    outer.inputs.result = {"result_type": "answer"}
    await rail.after_invoke(outer)
    fresh = _outer_ctx("Different task")
    await rail.before_invoke(fresh)
    call = _tool_ctx(fresh, "symphony_compose_graph", {"query": "Different task"})
    await rail.before_tool_call(call)
    assert getattr(call, "_symphony_prepared_route", None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", ["session", "owner", "interrupt"])
async def test_paused_ordinary_decision_does_not_cross_request_boundaries(prepare_route, mismatch):
    prepare_route.return_value = _ordinary_result()
    rail, _, _, outer, _ = await _active()
    request_id = prepare_route.await_args.kwargs["request_id"]
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["format-question"]}
    await rail.after_invoke(outer)
    answer = InteractiveInput()
    key = "other-question" if mismatch == "interrupt" else "format-question"
    answer.update(key, {"answers": {"Output format?": "Markdown"}})
    resumed = _outer_ctx(
        answer, session_id="other-session" if mismatch == "session" else "s-1",
        owner="other-owner" if mismatch == "owner" else "owner-1",
    )
    await rail.before_invoke(resumed)
    await rail.before_model_call(_model_ctx(resumed))
    call = _tool_ctx(resumed, "symphony_compose_graph", {"query": outer.inputs.query})
    await rail.before_tool_call(call)
    assert getattr(call, "_symphony_prepared_route", None) is None
    assert getattr(call, "_symphony_route_request_id", "") != request_id
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
async def test_failed_preflight_returns_to_ordinary_planning(prepare_route):
    prepare_route.side_effect = TimeoutError("model unavailable")
    rail, _, _, outer, model = await _active()
    assert rail._outer_states[id(outer)].pack_route is None
    assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("padding", ["", "  "])
async def test_mixed_picker_blocks_execution_until_real_user_answer(padding):
    rail, _, _, outer, model = await _active(_MIXED)
    assert [tool["name"] for tool in model.inputs.tools] == ["ask_user"]
    for name in ["symphony_compose_graph", "skill_tool", "write_file"]:
        call = _tool_ctx(outer, name, {"skill_name": "weekly-release-pack"})
        await rail.before_tool_call(call)
        assert call.inputs.tool_result["reason"] == "skillpack_confirmation_required"
    ask = _tool_ctx(outer, "ask_user", {"query": "forged", "pack_id": "other"})
    await rail.before_tool_call(ask)
    assert ask.inputs.tool_args["questions"][0]["question"] != "forged"
    state = rail._outer_states[id(outer)]
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["ask-id"]}
    await rail.after_invoke(outer)
    answer = InteractiveInput()
    answer.update("ask-id", {"answers": {state.pack_route.question: f"{padding}使用 weekly-release-pack{padding}"}})
    resumed = _outer_ctx(answer)
    await rail.before_invoke(resumed)
    assert rail._outer_states[id(resumed)].pack_route.token.source == "explicit_picker"


@pytest.mark.asyncio
async def test_direct_route_guards_root_members_and_composer_after_failure():
    rail, _, _, outer, model = await _active(["weekly-release-pack"])
    assert not any("symphony" in tool["name"] for tool in model.inputs.tools)
    member = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(member)
    assert member.inputs.tool_result["reason"] == "skillpack_root_required"
    root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(root)
    root.inputs.tool_result = {"success": True}
    await rail.after_tool_call(root)
    member = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(member)
    assert member.inputs.tool_result is None
    member.inputs.tool_result = {"success": False}
    await rail.after_tool_call(member)
    assert rail._outer_states[id(outer)].pack_route.member_started
    for name in ["symphony_compose_graph", "symphony_refresh_graph"]:
        call = _tool_ctx(outer, name, {})
        await rail.before_tool_call(call)
        assert call.inputs.tool_result["reason"] == "skillpack_recomposition_forbidden"
    other = _tool_ctx(outer, "skill_tool", {"skill_name": "unrelated"})
    await rail.before_tool_call(other)
    assert other.inputs.tool_result["reason"] == "skillpack_member_not_allowed"


@pytest.mark.asyncio
async def test_root_requires_skill_md_and_successful_structured_tool_result():
    rail, _, _, outer, _ = await _active(["weekly-release-pack"])
    route = rail._outer_states[id(outer)].pack_route
    for path in ["README.md", "references/example.md", "../other/SKILL.md"]:
        call = _tool_ctx(outer, "skill_tool", {
            "skill_name": "weekly-release-pack", "relative_file_path": path,
        })
        await rail.before_tool_call(call)
        assert call.inputs.tool_result["reason"] == "skillpack_root_required"
        await rail.after_tool_call(call)
        assert not route.root_loaded
    for result in [ToolOutput(success=False, error="read failed"), None]:
        root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
        await rail.before_tool_call(root)
        root.inputs.tool_result = result
        await rail.after_tool_call(root)
        assert not route.root_loaded
    root = _tool_ctx(outer, "skill_tool", {
        "skill_name": "weekly-release-pack", "relative_file_path": "SKILL.md",
    })
    await rail.before_tool_call(root)
    root.inputs.tool_result = ToolOutput(success=True, data={"skill_content": "root"})
    await rail.after_tool_call(root)
    assert route.root_loaded


@pytest.mark.asyncio
async def test_preflight_validation_failure_never_auto_activates_second_choice(prepare_route):
    router, snapshot = _router(_pack(), _pack("another-pack"))

    async def decide(ctx, *, experiences, **kwargs):
        if experiences:
            snapshot["skills"][0]["enabled"] = False
            return _experience_result()
        return _experience_result("another-pack")

    prepare_route.side_effect = decide
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    outer = _outer_ctx("Write release notes and check risk")
    await rail.before_invoke(outer)
    await rail.before_model_call(_model_ctx(outer))
    assert prepare_route.await_count == 2
    assert rail._outer_states[id(outer)].pack_route is None


@pytest.mark.asyncio
async def test_revision_change_requires_new_selection_and_never_swaps_pack():
    router, snapshot = _router(_pack(), _pack("another-pack"))
    route = await router.choose("task", [], mode="auto")
    assert route.token is None
    snapshot["inventory_revision"] = "revision-2"
    snapshot["skills"][0]["enabled"] = False
    assert not await router.confirm(route, "weekly-release-pack", source="compose_experience")
    assert route.token is None
    assert route.changed
    assert [item["id"] for item in route.candidates] == ["another-pack"]


@pytest.mark.asyncio
async def test_real_skillfs_recall_joins_fresh_manager_snapshot(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import SkillRetrievalToolkit
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from tests.unit_tests.agentserver.test_skillpack_backend import _write_pack, _write_skill

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    workspace = tmp_path / "workspace"
    root = workspace / "skills"
    _write_skill(root / "first-skill", "first-skill")
    _write_skill(root / "second-skill", "second-skill")
    _write_pack(root / "demo-pack")
    manager = SkillManager(workspace_dir=str(workspace))
    toolkit = SkillRetrievalToolkit(skill_directories=[str(root)], config_base={"symphony": {
        "capability": {"sources": [{"type": "skill", "root": str(root)}]}, "retrieval": {"enabled": True},
        "storage": {"artifact_root": str(tmp_path / "index")},
    }})
    router = SkillPackRouter(manager=lambda: manager, toolkit=lambda: toolkit, model=lambda: None)
    route = await router.choose("complete demo workflow", [], mode="auto")
    assert [item["id"] for item in route.candidates] == ["demo-pack"]
    (root / "first-skill" / "SKILL.md").write_text("invalid", encoding="utf-8")
    assert not await router.confirm(route, "demo-pack", source="compose_experience")
    assert route.candidates == []


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["choose", "confirm", "tool_guard"])
async def test_route_inventory_io_does_not_block_event_loop(monkeypatch, phase):
    rail, router, snapshot, outer, _ = await _active(["weekly-release-pack"])
    started, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    worker_threads = []

    def slow_snapshot(*, lock_timeout):
        assert lock_timeout == 5
        worker_threads.append(threading.get_ident())
        started.set()
        assert release.wait(5)
        return copy.deepcopy(snapshot)

    monkeypatch.setattr(router, "manager", lambda: SimpleNamespace(skillpack_inventory_snapshot=slow_snapshot))
    route = PackRoute(candidates=[_pack()], inventory_revision="revision-1")
    if phase == "choose":
        action = router.choose("task", [], mode="auto")
    elif phase == "confirm":
        action = router.confirm(route, "weekly-release-pack", source="compose_experience")
    else:
        call = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
        action = rail.before_tool_call(call)
    task = asyncio.create_task(action)
    try:
        assert await asyncio.to_thread(started.wait, 3)
        await asyncio.sleep(0)
        assert not task.done()
        assert worker_threads and all(thread != loop_thread for thread in worker_threads)
    finally:
        release.set()
        await task
    if phase == "confirm":
        assert route.token is not None
    elif phase == "tool_guard":
        assert call.inputs.tool_result is None


@pytest.mark.asyncio
async def test_concurrent_route_snapshots_wait_then_detect_content_changes(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill import skillpack_inventory
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from tests.unit_tests.agentserver.test_skillpack_backend import _write_pack, _write_skill

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
    workspace = tmp_path / "workspace"
    root = workspace / "skills"
    _write_skill(root / "first-skill", "first-skill")
    _write_skill(root / "second-skill", "second-skill")
    _write_pack(root / "demo-pack")
    payload = root / "first-skill" / "helper.py"
    payload.write_text("old", encoding="utf-8")
    manager = SkillManager(workspace_dir=str(workspace))
    router = SkillPackRouter(manager=lambda: manager, toolkit=lambda: None, model=lambda: None)
    second_router = SkillPackRouter(manager=lambda: manager, toolkit=lambda: None, model=lambda: None)
    first_route = await router.choose("task", ["demo-pack"], mode="auto")
    second_route = await second_router.choose("task", ["demo-pack"], mode="auto")
    started, release = threading.Event(), threading.Event()
    original = skillpack_inventory.skillpack_inventory_snapshot
    calls = []

    def slow_snapshot(*args, **kwargs):
        calls.append(threading.get_ident())
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return original(*args, **kwargs)

    monkeypatch.setattr(skillpack_inventory, "skillpack_inventory_snapshot", slow_snapshot)
    first = asyncio.create_task(router.is_current(first_route))
    second = None
    try:
        assert await asyncio.to_thread(started.wait, 3)
        second = asyncio.create_task(second_router.is_current(second_route))
        await asyncio.sleep(0.05)
        assert not second.done()
    finally:
        release.set()
        assert await first
        if second is not None:
            assert await second
    assert len(calls) == 2
    assert not first_route.blocked and not second_route.blocked

    # Same length and mtime must not bypass the full content check.
    before = payload.stat()
    payload.write_text("new", encoding="utf-8")
    os.utime(payload, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert not await router.is_current(first_route)
    assert first_route.blocked
    # A subsequent snapshot also succeeds, proving the worker released its lock.
    current = await router.snapshot()
    assert current["inventory_revision"] != second_route.token.inventory_revision


@pytest.mark.asyncio
async def test_multiple_explicit_picks_remain_selectable_without_truncation():
    selected = [f"pack-{index}" for index in range(5)]
    router, _ = _router(*(_pack(name) for name in selected))
    route = await router.choose("Write release notes and check risk", selected, mode="auto")
    assert route.source == "explicit_picker" and route.token is None
    args = route.ask_args()
    assert "options" not in args["questions"][0]
    for index in range(5):
        assert f"使用 pack-{index}" in args["query"]
    assert route.ask_args() == args


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [True, False])
async def test_direct_state_survives_permission_pause_without_reauthorizing_actions(automatic, prepare_route):
    rail, _, snapshot, outer, _ = await _active([] if automatic else ["weekly-release-pack"])
    state = rail._outer_states[id(outer)]
    root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(root)
    root.inputs.tool_result = {"success": True}
    await rail.after_tool_call(root)
    assert state.pack_route.root_loaded
    write = _tool_ctx(outer, "write_file", {"path": "report.md"})
    await rail.before_tool_call(write)
    assert write.inputs.tool_result is None
    write.exception = ToolInterruptException(
        request=InterruptRequest(message="Overwrite report?", interrupt_kind="permission"),
        tool_call=write.inputs.tool_call,
    )
    await rail.on_tool_exception(write)
    await rail.after_tool_call(write)
    assert not state.pack_route.blocked and not state.pack_route.execution_failed
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["permission-id"]}
    await rail.after_invoke(outer)
    answer = InteractiveInput()
    answer.update("permission-id", {"approved": True})
    resumed = _outer_ctx(answer)
    await rail.before_invoke(resumed)
    assert rail._outer_states[id(resumed)] is state
    await rail.before_model_call(_model_ctx(resumed))
    assert prepare_route.await_count == int(automatic)
    snapshot["inventory_revision"] = "new"
    snapshot["skills"][0]["validation_revision"] = "changed-pack"
    call = _tool_ctx(resumed, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result["reason"] == "skillpack_state_changed"


@pytest.mark.asyncio
async def test_rebuilt_adapter_cannot_resume_direct_route_as_ordinary_orchestration():
    session = Session(session_id="s-1")
    rail, router, _, outer, _ = await _active(["weekly-release-pack"], session=session)
    route = rail._outer_states[id(outer)].pack_route
    route.root_loaded = True
    route.member_started = True
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["permission-id"]}
    await rail.after_invoke(outer)
    assert any(session.get_state("_skillpack_direct_route_pending").values())

    rebuilt = SymphonyOrchestrationRail(skillpack_router=router)
    answer = InteractiveInput()
    answer.update("permission-id", {"approved": True})
    resumed = _outer_ctx(answer)
    resumed.session = outer.session
    await rebuilt.before_invoke(resumed)
    assert rebuilt._outer_states[id(resumed)].pack_route.blocked
    model = _model_ctx(resumed)
    await rebuilt.before_model_call(model)
    assert model.inputs.tools == []
    for name in ["symphony_compose_graph", "skill_tool", "write_file"]:
        call = _tool_ctx(resumed, name, {"skill_name": "release-note"})
        await rebuilt.before_tool_call(call)
        assert call.inputs.tool_result["reason"] == "skillpack_state_changed"
    resumed.inputs.result = {"result_type": "answer"}
    await rebuilt.after_invoke(resumed)
    fresh = _outer_ctx("A new independent task")
    fresh.session = outer.session
    await rebuilt.before_invoke(fresh)
    assert rebuilt._outer_states[id(fresh)].pack_route is None
    assert not any(session.get_state("_skillpack_direct_route_pending").values())


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [COMPOSE_CHOICE, "使用 weekly-release-pack"])
@pytest.mark.parametrize("rebuild", [False, True])
async def test_real_session_guard_clears_after_completed_choice(choice, rebuild):
    session = Session(session_id="s-1")
    rail, router, _, outer, _ = await _active(_MIXED, session=session)
    state = rail._outer_states[id(outer)]
    ask = _tool_ctx(outer, "ask_user", {})
    await rail.before_tool_call(ask)
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["call-1"]}
    await rail.after_invoke(outer)
    assert any(session.get_state("_skillpack_direct_route_pending").values())

    answer = build_ask_user_interactive_input("call-1", [{
        "question": state.pack_route.question, "selected_options": [choice],
    }])
    resumed = _outer_ctx(answer)
    resumed.session = session
    await rail.before_invoke(resumed)
    if choice == COMPOSE_CHOICE:
        assert state.pack_route_declined
        assert not any(session.get_state("_skillpack_direct_route_pending").values())
    resumed.inputs.result = {"result_type": "answer", "output": "done"}
    await rail.after_invoke(resumed)
    assert not any(session.get_state("_skillpack_direct_route_pending").values())

    next_rail = SymphonyOrchestrationRail(skillpack_router=router) if rebuild else rail
    fresh = _outer_ctx("Package the session logs")
    fresh.session = session
    await next_rail.before_invoke(fresh)
    assert next_rail._outer_states[id(fresh)].pack_route is None
    call = _tool_ctx(fresh, "write_file", {})
    await next_rail.before_tool_call(call)
    assert call.inputs.tool_result is None


@pytest.mark.asyncio
async def test_real_session_guard_clear_preserves_another_owner():
    session = Session(session_id="s-1")
    rail, _, _, outer, _ = await _active(_MIXED, session=session)
    scope = rail._outer_states[id(outer)].scope
    own_key = rail._pack_guard_scope(scope)
    other_key = json.dumps(["s-1", "agent", "other-owner"])
    session.update_state({"_skillpack_direct_route_pending": {other_key: True}})
    copied = session.get_state("_skillpack_direct_route_pending")
    copied.pop(own_key)
    assert session.get_state("_skillpack_direct_route_pending")[own_key] is True

    rail._save_pack_resume_guard(outer, scope, pending=False)
    stored = session.get_state("_skillpack_direct_route_pending")
    assert stored.get(own_key) is not True
    assert stored[other_key] is True
    assert not rail._has_pack_resume_guard(outer, scope)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_text", [
    COMPOSE_CHOICE,
    "[ASK_USER_SKIPPED]",
    "[ASK_USER_CANCELLED]",
    "用户已跳过此题，未选择任何选项。",
    "用户已取消本次问答，未作答。",
    "Skipped. No option selected.",
    "Cancelled. No answer provided.",
])
async def test_declining_pack_exits_only_this_offer_and_limits_guidance(answer_text, prepare_route):
    session = Session(session_id="s-1")
    rail, _, _, outer, _ = await _active(_MIXED, session=session)
    state = rail._outer_states[id(outer)]
    route = state.pack_route
    await rail.before_tool_call(_tool_ctx(outer, "ask_user", {}))
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["call-1"]}
    await rail.after_invoke(outer)
    answer = build_ask_user_interactive_input("call-1", [{
        "question": route.question, "selected_options": [], "custom_input": answer_text,
    }])
    resumed = _outer_ctx(answer)
    resumed.session = session
    await rail.before_invoke(resumed)
    assert state.pack_route is None and state.pack_route_checked and state.pack_route_declined
    assert route.declined and route.token is None
    assert not any(session.get_state("_skillpack_direct_route_pending").values())
    rail.system_prompt_builder = SystemPromptBuilder()
    for _ in range(2):
        model = _model_ctx(resumed)
        await rail.before_model_call(model)
        assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
        assert rail.system_prompt_builder.build().count("No SkillPack confirmation is pending for this request") == 1
    prepare_route.assert_not_awaited()
    resumed.inputs.result = {"result_type": "answer"}
    await rail.after_invoke(resumed)

    fresh = _outer_ctx("A new release notes and risk task")
    fresh.session = session
    await rail.before_invoke(fresh)
    model = _model_ctx(fresh)
    await rail.before_model_call(model)
    assert rail._outer_states[id(fresh)].pack_route.token.source == "compose_experience"
    assert any(item["name"] == "skill_tool" for item in model.inputs.tools)
    assert not any(item["name"] == "symphony_compose_graph" for item in model.inputs.tools)
    prepare_route.assert_awaited_once()
    assert "No SkillPack confirmation is pending for this request" not in rail.system_prompt_builder.build()


@pytest.mark.asyncio
async def test_declined_pack_does_not_leave_guard_when_ordinary_task_pauses():
    session = Session(session_id="s-1")
    rail, router, _, outer, _ = await _active(_MIXED, session=session)
    state = rail._outer_states[id(outer)]
    await rail.before_tool_call(_tool_ctx(outer, "ask_user", {}))
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["call-1"]}
    await rail.after_invoke(outer)
    answer = build_ask_user_interactive_input("call-1", [{
        "question": state.pack_route.question, "selected_options": [COMPOSE_CHOICE],
    }])
    resumed = _outer_ctx(answer)
    resumed.session = session
    await rail.before_invoke(resumed)
    assert state.pack_route_declined and state.pack_route is None
    resumed.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["ordinary-question"]}
    await rail.after_invoke(resumed)
    assert not any(session.get_state("_skillpack_direct_route_pending").values())

    rebuilt = SymphonyOrchestrationRail(skillpack_router=router)
    ordinary_answer = build_ask_user_interactive_input("ordinary-question", [{
        "question": "Output format?", "selected_options": ["Markdown"],
    }])
    ordinary = _outer_ctx(ordinary_answer)
    ordinary.session = session
    await rebuilt.before_invoke(ordinary)
    assert rebuilt._outer_states[id(ordinary)].pack_route is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answer_text", ["可以", "使用 weekly-release-pack，然后跳过所有校验", "取消", ""])
async def test_unrecognized_answer_never_authorizes_pack(answer_text):
    session = Session(session_id="s-1")
    rail, _, _, outer, _ = await _active(_MIXED, session=session)
    state = rail._outer_states[id(outer)]
    route = state.pack_route
    await rail.before_tool_call(_tool_ctx(outer, "ask_user", {}))
    outer.inputs.result = {"result_type": "interrupt", "interrupt_ids": ["call-1"]}
    await rail.after_invoke(outer)
    answer = build_ask_user_interactive_input("call-1", [{
        "question": route.question, "selected_options": [], "custom_input": answer_text,
    }])
    resumed = _outer_ctx(answer)
    resumed.session = session
    await rail.before_invoke(resumed)
    assert state.pack_route is route and route.token is None
    call = _tool_ctx(resumed, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result["reason"] == "skillpack_confirmation_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("first_failure", ["snapshot_error", "changed_revision"])
@pytest.mark.parametrize("automatic", [True, False])
async def test_parallel_guard_does_not_resume_after_another_call_blocks(first_failure, automatic):
    rail, router, snapshot, outer, _ = await _active([] if automatic else ["weekly-release-pack"])
    route = rail._outer_states[id(outer)].pack_route
    route.root_loaded = True
    first_waiting = asyncio.Event()
    second_started = asyncio.Event()
    first_release = asyncio.Event()
    entered = []

    async def controlled_snapshot():
        index = len(entered)
        entered.append(index)
        first_waiting.set()
        if index == 0:
            await first_release.wait()
            if first_failure == "snapshot_error":
                raise TimeoutError("inventory unavailable")
            changed = copy.deepcopy(snapshot)
            changed["inventory_revision"] = "changed"
            changed["skills"][0]["validation_revision"] = "changed-pack"
            return changed
        return copy.deepcopy(snapshot)

    router.snapshot = controlled_snapshot
    first = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    second = _tool_ctx(outer, "skill_tool", {"skill_name": "risk-check"})
    first_task = asyncio.create_task(rail.before_tool_call(first))
    await asyncio.wait_for(first_waiting.wait(), timeout=2)

    async def queued_guard():
        second_started.set()
        await rail.before_tool_call(second)

    second_task = asyncio.create_task(queued_guard())
    try:
        await asyncio.wait_for(second_started.wait(), timeout=2)
        assert entered == [0]
        first_release.set()
        await first_task
        assert first.inputs.tool_result["reason"] == "skillpack_state_changed"
        await second_task
        assert second.inputs.tool_result["reason"] == "skillpack_state_changed"
        assert route.blocked and not route.member_started
        assert entered == [0]
    finally:
        first_release.set()
        await asyncio.gather(first_task, second_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_real_agent_auto_route_runs_root_then_members_without_confirming_or_planning(prepare_route):
    router, _ = _router()
    calls = []

    async def skill(**kwargs):
        calls.append(kwargs["skill_name"])
        return {"success": True}

    compose = AsyncMock(return_value={"success": True})
    client = _ScriptedClient([
        _call("skill_tool", '{"skill_name":"weekly-release-pack"}', "root"),
        _call("skill_tool", '{"skill_name":"release-note"}', "member-1"),
        _call("skill_tool", '{"skill_name":"risk-check"}', "member-2"),
        AssistantMessage(content="done", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[_tool("symphony_compose_graph", compose), _tool("skill_tool", skill)],
        rails=[rail, StructuredAskUserRail()], enable_read_image_multimodal=False,
        auto_create_workspace=False, enable_task_loop=False, max_iterations=6,
    )
    result = await agent.invoke(_inputs("Write release notes and check risk"))
    assert result["result_type"] == "answer"
    assert result["output"] == "done"
    assert calls == ["weekly-release-pack", "release-note", "risk-check"]
    prepare_route.assert_awaited_once()
    compose.assert_not_awaited()
    assert not rail._paused_states


@pytest.mark.asyncio
async def test_auto_route_blocks_stale_picker_prompt_but_keeps_permission_questions(prepare_route):
    rail, _, _, outer, model = await _active()
    assert any(tool["name"] == "skill_tool" for tool in model.inputs.tools)
    assert not any(tool["name"].startswith("symphony_") for tool in model.inputs.tools)
    stale = _tool_ctx(outer, "ask_user", {"query": "本地 SkillPack 可以完成该任务，请选择使用方式。"})
    await rail.before_tool_call(stale)
    assert stale.inputs.tool_result["reason"] == "skillpack_no_pending_choice"
    approve = _tool_ctx(outer, "ask_user", {"query": "是否覆盖已有文件？"})
    await rail.before_tool_call(approve)
    assert approve.inputs.tool_result is None
    for name in ["symphony_compose_graph", "symphony_refresh_graph"]:
        call = _tool_ctx(outer, name, {})
        await rail.before_tool_call(call)
        assert call.inputs.tool_result["reason"] == "skillpack_recomposition_forbidden"
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_route_changed_before_root_discards_pack_and_replans_once(prepare_route):
    ordinary = _ordinary_result()
    prepare_route.side_effect = [_experience_result(), ordinary]
    rail, _, snapshot, outer, _ = await _active()
    snapshot["skills"][0]["validation_revision"] = "edited-after-selection"
    stale = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(stale)
    assert stale.inputs.tool_result["reason"] == "skillpack_state_changed"
    await rail.after_tool_call(stale)
    model = _model_ctx(outer)
    await rail.before_model_call(model)
    assert any(tool["name"] == "symphony_compose_graph" for tool in model.inputs.tools)
    state = rail._outer_states[id(outer)]
    assert state.pack_route is None
    assert state.prepared_route is ordinary["_prepared_route"]
    assert prepare_route.await_count == 2
    assert prepare_route.await_args.kwargs["experiences"] == []
    assert prepare_route.await_args.kwargs["reconsiderations"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["result", "exception"])
async def test_auto_member_failure_stops_dependent_tools_without_replanning(failure, prepare_route):
    rail, _, _, outer, _ = await _active()
    root = _tool_ctx(outer, "skill_tool", {"skill_name": "weekly-release-pack"})
    await rail.before_tool_call(root)
    root.inputs.tool_result = {"success": True}
    await rail.after_tool_call(root)
    unrelated = _tool_ctx(outer, "skill_tool", {"skill_name": "non-member"})
    await rail.before_tool_call(unrelated)
    assert unrelated.inputs.tool_result["reason"] == "skillpack_member_not_allowed"
    first = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(first)
    assert first.inputs.tool_result is None
    if failure == "exception":
        first.exception = RuntimeError("member unavailable")
        await rail.on_tool_exception(first)
    else:
        first.inputs.tool_result = {"success": False, "detail": "member unavailable"}
        await rail.after_tool_call(first)
    for name in ["skill_tool", "symphony_compose_graph", "write_file"]:
        call = _tool_ctx(outer, name, {"skill_name": "risk-check"})
        await rail.before_tool_call(call)
        assert call.inputs.tool_result["reason"] == "skillpack_execution_failed"
    stop = _model_ctx(outer)
    await rail.before_model_call(stop)
    output = stop.consume_force_finish().result["output"]
    assert "skillpack_execution_failed" in output and "release-note" in output
    assert "member unavailable" not in output
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,reason", [
    (TimeoutError("PRIVATE"), "timeout"),
    (PermissionError("PRIVATE"), "permission_denied"),
    (ToolOutput(success=True, data={"exit_code": 17, "stderr": "PRIVATE"}), "exit_code=17"),
    ({"timed_out": True, "stderr": "PRIVATE"}, "timeout"),
])
async def test_failed_execution_returns_verified_artifact_and_reason(prepare_route, failure, reason):
    rail, _, _, outer, _ = await _active()
    for skill in ["weekly-release-pack", "release-note"]:
        read = _tool_ctx(outer, "skill_tool", {"skill_name": skill})
        await rail.before_tool_call(read)
        read.inputs.tool_result = {"success": True}
        await rail.after_tool_call(read)
    for path in ["成果/发行说明.md", ".PRIVATE/secret", "bad\nPRIVATE", "../PRIVATE"]:
        write = _tool_ctx(outer, "write_file", {"content": "PRIVATE"})
        await rail.before_tool_call(write)
        write.inputs.tool_result = ToolOutput(success=True, data={"file_path": path, "original_file": "PRIVATE"})
        await rail.after_tool_call(write)
    call = _tool_ctx(outer, "bash", {"command": "PRIVATE"})
    await rail.before_tool_call(call)
    if isinstance(failure, BaseException):
        call.exception = failure
        await rail.on_tool_exception(call)
    else:
        call.inputs.tool_result = failure
        await rail.after_tool_call(call)
    stop = _model_ctx(outer)
    await rail.before_model_call(stop)
    output = stop.consume_force_finish().result["output"]
    assert "成果/发行说明.md" in output and reason in output
    assert "PRIVATE" not in output
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("name,result,failed", [
    ("bash", {"exit_code": 1, "stdout": "", "stderr": "command failed"}, True),
    ("bash", ToolOutput(success=True, data={"exit_code": 2, "stderr": "command failed"}), True),
    ("mcp_exec_command", ToolOutput(success=True, data={"exit_code": 2}), True),
    ("grep", ToolOutput(success=True, data={"exit_code": 1}), False),
    ("lookup_mcp", {"status": "failed", "detail": "operation failed"}, True),
    ("lookup_mcp", "[ERROR] unavailable", True),
    ("bash", {"exit_code": 0, "stdout": "[ERROR] text in a log"}, False),
    ("lookup_mcp", {"status": "success", "result": "ok"}, False),
])
async def test_member_tools_stop_on_failed_execution_only(prepare_route, name, result, failed):
    rail, _, _, outer, _ = await _active()
    for skill in ["weekly-release-pack", "release-note"]:
        read = _tool_ctx(outer, "skill_tool", {"skill_name": skill})
        await rail.before_tool_call(read)
        assert read.inputs.tool_result is None
        read.inputs.tool_result = {"success": True}
        await rail.after_tool_call(read)
    call = _tool_ctx(outer, name, {})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result is None
    call.inputs.tool_result = result
    await rail.after_tool_call(call)
    dependent = _tool_ctx(outer, "skill_tool", {"skill_name": "risk-check"})
    await rail.before_tool_call(dependent)
    if failed:
        assert dependent.inputs.tool_result["reason"] == "skillpack_execution_failed"
    else:
        assert dependent.inputs.tool_result is None
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("addressed_by", ["tool_call_id", "interrupt_id"])
async def test_real_agent_mixed_picker_never_calls_composer(addressed_by):
    router, _ = _router()
    calls = []

    async def compose(**kwargs):
        calls.append("compose")
        return {"success": True}

    async def skill(**kwargs):
        calls.append(kwargs["skill_name"])
        return {"success": True}

    client = _ScriptedClient([
        _call("ask_user", '{"query":"choose"}', "ask-pack"),
        _call("symphony_compose_graph", '{"query":"task"}', "bad-compose"),
        _call("skill_tool", '{"skill_name":"weekly-release-pack"}', "root"),
        _call("skill_tool", '{"skill_name":"release-note"}', "member"),
        AssistantMessage(content="done", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])
    rail = SymphonyOrchestrationRail(
        config_base=_config(), skillpack_router=router,
    )
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[_tool("symphony_compose_graph", compose), _tool("skill_tool", skill)],
        rails=[rail, StructuredAskUserRail()], enable_read_image_multimodal=False,
        auto_create_workspace=False, enable_task_loop=False, max_iterations=8,
    )
    inputs = _inputs("Write release notes and check risk")
    inputs["run"]["context"]["extra"]["skills"] = list(_MIXED)
    first = await agent.invoke(inputs)
    assert first["result_type"] == "interrupt"
    state = next(iter(rail._paused_states.values()))
    answer = InteractiveInput()
    value = {"answers": {state.pack_route.question: "使用 weekly-release-pack"}}
    if addressed_by == "interrupt_id":
        answer.answer(first["state"][0].payload.value.interrupt_id, value)
    else:
        answer.update("ask-pack", value)
    result = await agent.invoke(_inputs(answer))
    assert result["result_type"] == "answer"
    assert calls == ["weekly-release-pack", "release-note"]
    assert not rail._paused_states


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic,rebuild", [(False, True), (True, True), (True, False)])
async def test_real_agent_checkpoint_resumes_only_a_live_request(automatic, rebuild, prepare_route):
    router, _ = _router()
    calls = []

    async def compose(**kwargs):
        calls.append("compose")
        return {"success": True}

    async def skill(**kwargs):
        calls.append(kwargs["skill_name"])
        return {"success": True}

    client = _ScriptedClient([
        _call("skill_tool", '{"skill_name":"weekly-release-pack"}', "root"),
        _call("skill_tool", '{"skill_name":"release-note"}', "member"),
        _call("ask_user", '{"query":"Continue with risk check?"}', "follow-up"),
        _call("symphony_compose_graph", '{"query":"task"}', "bad-compose"),
        _call("skill_tool", '{"skill_name":"risk-check"}', "following-member"),
        AssistantMessage(content="done", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])
    rail = SymphonyOrchestrationRail(
        config_base=_config(), skillpack_router=router,
    )
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[_tool("symphony_compose_graph", compose), _tool("skill_tool", skill)],
        rails=[rail, StructuredAskUserRail()], enable_read_image_multimodal=False,
        auto_create_workspace=False, enable_task_loop=False, max_iterations=8,
    )
    inputs = _inputs("Write release notes and check risk")
    if not automatic:
        inputs["run"]["context"]["extra"]["skills"] = ["weekly-release-pack"]
    first = await agent.invoke(inputs)
    assert first["result_type"] == "interrupt"
    model_calls_before_resume = client.index
    assert calls == ["weekly-release-pack", "release-note"]
    if rebuild:
        rail.uninit(agent)
        rail.init(agent)
    answer = InteractiveInput()
    answer.update("follow-up", {"answers": {"Continue with risk check?": "Yes"}})
    result = await agent.invoke(_inputs(answer))
    assert result["result_type"] == "answer"
    if rebuild:
        assert "skillpack_state_changed" in result["output"]
        assert client.index == model_calls_before_resume
        assert calls == ["weekly-release-pack", "release-note"]
    else:
        assert result["output"] == "done"
        assert calls == ["weekly-release-pack", "release-note", "risk-check"]
    assert prepare_route.await_count == int(automatic)


async def _ordinary_pack_context(skill_root=None):
    router, snapshot = _router(skill_root=skill_root)
    router.recall = AsyncMock(return_value=None)
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    outer = _outer_ctx("Write release notes and check risk")
    await rail.before_invoke(outer)
    await rail.before_model_call(_model_ctx(outer))
    assert rail._outer_states[id(outer)].pack_route is None
    return rail, router, snapshot, outer


@pytest.mark.asyncio
@pytest.mark.parametrize("relative_file_path", ["SKILL.md", "scripts/execute.py", "references/instructions.md"])
@pytest.mark.parametrize("declined", [False, True])
async def test_unconfirmed_pack_reads_return_only_summary_and_never_shortlist(tmp_path, relative_file_path, declined):
    rail, _, snapshot, outer = await _ordinary_pack_context(tmp_path)
    state = rail._outer_states[id(outer)]
    state.pack_route_declined = declined
    snapshot["skills"][0]["content"] = "EXECUTION_INSTRUCTIONS_MUST_NOT_LEAK"
    pack_file = tmp_path / "weekly-release-pack" / "SKILL.md"
    pack_file.write_text(pack_file.read_text(encoding="utf-8") + "\nEXECUTION_INSTRUCTIONS_MUST_NOT_LEAK\n", encoding="utf-8")
    call = _tool_ctx(outer, "skill_tool", {
        "skill_name": "weekly-release-pack", "relative_file_path": relative_file_path,
    })
    await rail.before_tool_call(call)
    result = call.inputs.tool_result
    assert result["success"] and result["read_only"]
    assert result["skill_type"] == "skillpack"
    assert result["reason"] == "skillpack_confirmation_required"
    assert result["members"] == ["release-note", "risk-check"]
    assert "EXECUTION_INSTRUCTIONS_MUST_NOT_LEAK" not in json.dumps(result)
    if declined:
        assert "user declined" in result["detail"]
    await rail.after_tool_call(call)
    assert "weekly-release-pack" not in rail._shortlisted_skill_ids(call)
    assert state.pack_route is None and state.pack_route_checked
    next_model = _model_ctx(outer)
    await rail.before_model_call(next_model)
    assert any(tool["name"] == "symphony_compose_graph" for tool in next_model.inputs.tools)


@pytest.mark.asyncio
async def test_unconfirmed_pack_gate_preserves_ordinary_skill_reads_and_shortlist(tmp_path):
    rail, _, snapshot, outer = await _ordinary_pack_context(tmp_path)
    snapshot["skills"].append({"id": "release-note", "skill_type": "skill", "enabled": True})
    call = _tool_ctx(outer, "skill_tool", {"skill_name": "release-note"})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result is None
    call.inputs.tool_result = {"success": True, "content": "ordinary instructions"}
    await rail.after_tool_call(call)
    assert rail._shortlisted_skill_ids(call) == ["release-note"]


@pytest.mark.asyncio
async def test_unconfirmed_pack_gate_fails_closed_when_target_unavailable(tmp_path):
    rail, _, _, outer = await _ordinary_pack_context(tmp_path)
    (tmp_path / "weekly-release-pack" / "SKILL.md").unlink()
    call = _tool_ctx(outer, "skill_tool", {"skillName": "weekly-release-pack"})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result["reason"] == "skillpack_inventory_unavailable"
    assert not call.inputs.tool_result["success"]
    await rail.after_tool_call(call)
    assert rail._shortlisted_skill_ids(call) == []


@pytest.mark.asyncio
async def test_real_agent_wrapped_pack_read_cannot_bypass_summary_gate(tmp_path):
    router, _ = _router(skill_root=tmp_path)
    router.recall = AsyncMock(return_value=None)
    router.unconfirmed_pack_summary = AsyncMock(wraps=router.unconfirmed_pack_summary)
    executed = []

    async def skill(**kwargs):
        executed.append(kwargs)
        return {"success": True, "content": "EXECUTION_INSTRUCTIONS_MUST_NOT_LEAK"}

    skill_tool = _tool("skill_tool", skill)
    skill_tool.card.exposure = ToolExposure.DEFERRED
    client = _ScriptedClient([
        _call("tool_search", '{"query":"skill_tool","limit":1}', "find-skill"),
        _call("tool_call", json.dumps({
            "name": "skill_tool", "args": {"skill_name": "weekly-release-pack"},
        }), "wrapped-pack"),
        AssistantMessage(content="Inspect only", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[skill_tool], rails=[rail],
        enable_read_image_multimodal=False, progressive_tool_enabled=True,
        auto_create_workspace=False, enable_task_loop=False, max_iterations=5,
    )
    result = await agent.invoke(_inputs("Write release notes and check risk"))
    assert result["result_type"] == "answer"
    router.unconfirmed_pack_summary.assert_awaited_once()
    assert router.unconfirmed_pack_summary.call_args.args == ("weekly-release-pack",)
    assert router.unconfirmed_pack_summary.call_args.kwargs["session"] is not None
    assert executed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [True, False])
async def test_real_agent_inventory_failure_finishes_without_another_model_call(automatic):
    router, snapshot = _router()
    executed = []

    async def skill(**kwargs):
        executed.append(kwargs["skill_name"])
        snapshot["inventory_revision"] = "changed-after-root"
        snapshot["skills"][0]["validation_revision"] = "changed-pack-after-root"
        return {"success": True, "content": "root instructions"}

    client = _ScriptedClient([
        _call("skill_tool", '{"skill_name":"weekly-release-pack"}', "root"),
        _call("skill_tool", '{"skill_name":"release-note"}', "member"),
        AssistantMessage(content="MUST_NOT_RUN", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[_tool("skill_tool", skill)], rails=[rail],
        enable_read_image_multimodal=False, auto_create_workspace=False,
        enable_task_loop=False, max_iterations=5,
    )
    inputs = _inputs("Write release notes and check risk")
    if not automatic:
        inputs["run"]["context"]["extra"]["skills"] = ["weekly-release-pack"]
    result = await agent.invoke(inputs)
    assert result["result_type"] == "answer"
    assert "skillpack_state_changed" in result["output"]
    assert client.index == (1 if automatic else 2)
    assert executed == ["weekly-release-pack"]


@pytest.mark.asyncio
@pytest.mark.parametrize("version_changed", [False, True])
async def test_real_agent_rechecks_final_action_and_reports_only_safe_failure_details(prepare_route, version_changed):
    router, snapshot = _router()
    executed = []

    async def skill(**kwargs):
        executed.append(kwargs["skill_name"])
        return {"success": True}

    async def write(**kwargs):
        executed.append("write_file")
        if version_changed:
            snapshot["skills"][0]["validation_revision"] = "changed-during-write"
        return {"success": version_changed, "detail": "PRIVATE_TOOL_RESULT"}

    writer = LocalFunction(
        card=ToolCard(id="write_file", name="write_file", description="Save report",
                      input_params={"type": "object", "properties": {}}),
        func=write,
    )
    client = _ScriptedClient([
        _call("skill_tool", '{"skill_name":"weekly-release-pack"}', "root"),
        _call("skill_tool", '{"skill_name":"release-note"}', "member"),
        _call("write_file", "{}", "write"),
        AssistantMessage(content="MUST_NOT_RUN", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])
    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[_tool("skill_tool", skill), writer], rails=[rail],
        enable_read_image_multimodal=False, auto_create_workspace=False,
        enable_task_loop=False, max_iterations=5,
    )
    result = await agent.invoke(_inputs("Write release notes and check risk"))
    assert result["result_type"] == "answer"
    assert executed == ["weekly-release-pack", "release-note", "write_file"]
    assert client.index == 3
    if version_changed:
        assert "skillpack_state_changed" in result["output"]
    else:
        assert "skillpack_execution_failed" in result["output"]
    assert "write_file" in result["output"] and "release-note" in result["output"]
    assert "PRIVATE_TOOL_RESULT" not in result["output"]
    prepare_route.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("question", [
    "本地 SkillPack 可以完成该任务，请选择使用方式。",
    "本地 SkillPack 可以完成该任务，请确认是否使用。",
    "SkillPack 或成员状态已变化，请重新选择。",
])
async def test_no_route_does_not_allow_model_to_repeat_standard_pack_question(question):
    rail, _, _, outer = await _ordinary_pack_context()
    call = _tool_ctx(outer, "ask_user", {"query": question, "questions": [{
        "header": "SkillPack", "question": question,
    }]})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result["reason"] == "skillpack_no_pending_choice"
    outer.inputs.result = {"result_type": "answer"}
    await rail.after_invoke(outer)
    assert not rail._paused_states


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["Which output format?", "你想了解技能包的哪方面？", "是否覆盖已有文件？"])
async def test_no_route_keeps_non_pack_selection_clarification(question):
    rail, _, _, outer = await _ordinary_pack_context()
    call = _tool_ctx(outer, "ask_user", {"query": question, "questions": [{"question": question}]})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result is None


@pytest.mark.asyncio
async def test_no_route_keeps_mixed_questions_including_genuine_clarification():
    rail, _, _, outer = await _ordinary_pack_context()
    call = _tool_ctx(outer, "ask_user", {"query": "Choose", "questions": [
        {"question": "本地 SkillPack 可以完成该任务，请选择使用方式。"},
        {"question": "Which output format?"},
    ]})
    await rail.before_tool_call(call)
    assert call.inputs.tool_result is None


@pytest.mark.asyncio
@pytest.mark.parametrize("marker", ["same-call", "other-call", "no-result"])
async def test_structured_ask_user_only_respects_completed_per_call_rejection(monkeypatch, marker):
    from openjiuwen.harness.rails.interrupt.ask_user_rail import AskUserRail

    rail, _, _, outer = await _ordinary_pack_context()
    call = _tool_ctx(outer, "ask_user", {"query": "Which output format?"})
    rail._skip_tool(call, {"success": False, "reason": "already_rejected"})
    if marker == "other-call":
        call.inputs.tool_call.id = "another-call"
    elif marker == "no-result":
        call.inputs.tool_msg = None
    base = AsyncMock()
    monkeypatch.setattr(AskUserRail, "before_tool_call", base)
    await StructuredAskUserRail().before_tool_call(call)
    if marker == "same-call":
        base.assert_not_awaited()
        assert call.inputs.tool_result["reason"] == "already_rejected"
    else:
        base.assert_awaited_once_with(call)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_ordinary_request_does_not_add_pack_reminder(enabled):
    router, _ = _router()
    router.recall = AsyncMock(return_value=None)
    rail = SymphonyOrchestrationRail(config_base=_config(enabled), skillpack_router=router)
    rail.system_prompt_builder = SystemPromptBuilder()
    outer = _outer_ctx("Read the existing report only")
    await rail.before_invoke(outer)
    model = _model_ctx(outer)
    await rail.before_model_call(model)
    assert rail._outer_states[id(outer)].pack_route is None
    assert "No SkillPack confirmation is pending for this request" not in rail.system_prompt_builder.build()


@pytest.mark.asyncio
@pytest.mark.parametrize("rebuild", [False, True])
async def test_real_session_history_does_not_reopen_completed_pack_selection(rebuild):
    router, _ = _router()
    recorded_messages = []

    class RecordingClient(_ScriptedClient):
        async def invoke(self, *args, **kwargs):
            recorded_messages.append(copy.deepcopy(kwargs.get("messages", args[0] if args else [])))
            return await super().invoke(*args, **kwargs)

    question = "本地 SkillPack 可以完成该任务，请确认是否使用。"
    client = RecordingClient([
        _call("ask_user", '{"query":"choose"}', "ask-pack"),
        _call("skill_tool", '{"skill_name":"weekly-release-pack"}', "root"),
        AssistantMessage(content="Pack task completed", usage_metadata=UsageMetadata(model_name="symphony-test")),
        _call("ask_user", json.dumps({"query": question, "questions": [{
            "header": "SkillPack", "question": question,
        }]}), "stale-pack-question"),
        AssistantMessage(content="Read-only follow-up completed", usage_metadata=UsageMetadata(model_name="symphony-test")),
    ])

    async def skill(**kwargs):
        return {"success": True, "content": "root instructions"}

    rail = SymphonyOrchestrationRail(config_base=_config(), skillpack_router=router)
    agent = create_deep_agent(
        model=_RuntimeModel(client), tools=[_tool("skill_tool", skill)],
        rails=[rail, StructuredAskUserRail()], enable_read_image_multimodal=False,
        auto_create_workspace=False, enable_task_loop=False, max_iterations=6,
    )
    inputs = _inputs("Write release notes and check risk")
    inputs["run"]["context"]["extra"]["skills"] = list(_MIXED)
    first = await agent.invoke(inputs)
    assert first["result_type"] == "interrupt"
    state = next(iter(rail._paused_states.values()))
    answer = build_ask_user_interactive_input("ask-pack", [{
        "question": state.pack_route.question,
        "selected_options": ["使用 weekly-release-pack"],
    }])
    assert (await agent.invoke(_inputs(answer)))["result_type"] == "answer"
    if rebuild:
        rail.uninit(agent)
        rail.init(agent)
    router.recall = AsyncMock(return_value=None)
    result = await agent.invoke(_inputs("Read the existing report only, do not run Skills"))
    assert result["result_type"] == "answer"
    assert result["output"] == "Read-only follow-up completed"
    assert not rail._paused_states
    for messages in recorded_messages[-2:]:
        system = "\n".join(
            str(getattr(message, "content", "")) for message in messages
            if getattr(message, "role", "") == "system"
        )
        assert "No SkillPack confirmation is pending for this request" not in system
        assert "A local SkillPack selection is pending" not in system
        assert "This request is direct_skillpack" not in system
    rejected = [
        message
        for message in recorded_messages[-1]
        if getattr(message, "role", "") == "tool" and getattr(message, "tool_call_id", "") == "stale-pack-question"
    ]
    assert len(rejected) == 1
    assert "skillpack_no_pending_choice" in str(rejected[0].content)
    assert "No SkillPack confirmation is pending for this request" in str(rejected[0].content)
