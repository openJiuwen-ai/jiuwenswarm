"""Host callbacks and the public Symphony route/plan boundary."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import openjiuwen.symphony as core_symphony
from openjiuwen.core.common.exception.errors import ValidationError
from openjiuwen.core.single_agent.rail.base import ModelCallInputs, ToolCallInputs

from jiuwenswarm.agents.harness.common.tools import symphony_toolkits as toolkit
from jiuwenswarm.common.symphony_config import symphony_config_from_dict
from jiuwenswarm.runtime.symphony import capabilities, service
from jiuwenswarm.runtime.symphony.llm import LLMConfig


_EXPERIENCE = {
    "id": "release-pack", "description": "Release report", "members": ["writer", "reviewer"],
    "when_to_use": "Prepare a release", "do_not_use": "Draft only", "required_inputs": "Release notes",
    "final_output": "Checked release report", "side_effects": "Writes the report",
}
_QUERY = "Prepare a checked release report from these notes."
_WITH_DEFER = pytest.mark.skipif(
    not hasattr(core_symphony, "PreparedRoute"), reason="Installed Symphony lacks deferred planning",
)


@pytest.fixture
def host(tmp_path, monkeypatch):
    skills = []
    for name in ("writer", "reviewer", "release-pack", "other-pack"):
        directory = tmp_path / "skills" / name
        directory.mkdir(parents=True)
        kind = "kind: skillpack\n" if name.endswith("-pack") else ""
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\n{kind}description: {name}\n---\nPrivate execution instructions",
            encoding="utf-8",
        )
        skills.append(SimpleNamespace(name=name, directory=directory, description=name))
    config = symphony_config_from_dict({
        "capability": {"sources": [{"type": "skill", "root": str(tmp_path / "skills")}]},
        "storage": {"artifact_root": str(tmp_path / "runtime")},
        "orchestration": {"enabled": True, "experience": {"enabled": True}},
    })
    agent = SimpleNamespace(
        configured_rails=lambda: [SimpleNamespace(get_skills_for_session=lambda session: skills)],
        ability_manager=SimpleNamespace(list=lambda: [], get=lambda name: None),
    )
    ctx = SimpleNamespace(agent=agent, session=None, inputs=ModelCallInputs(), extra={"run_context": {"extra": {}}})
    runtime_service = service.SwarmSymphonyService()
    selected = LLMConfig(model="request-model")
    monkeypatch.setattr(toolkit, "resolve_request_llm_config", {"ref": selected}.__getitem__)
    monkeypatch.setattr(toolkit, "get_swarm_symphony_service", lambda: runtime_service)
    monkeypatch.setattr(toolkit, "load_symphony_config", lambda *_: config)
    monkeypatch.setattr(service, "load_symphony_config", lambda: config)
    monkeypatch.setattr(service, "resolve_preferred_language", lambda: "zh")
    monkeypatch.setattr(service, "load_execution_disabled_skills", lambda **kwargs: [])
    monkeypatch.setattr(capabilities, "_installed_expert_candidates", AsyncMock(return_value=()))
    return SimpleNamespace(ctx=ctx, service=runtime_service, selected=selected, skills=skills, config=config)


async def _preflight(host, *, experiences=(_EXPERIENCE,), reconsiderations=0):
    return await toolkit.prepare_experience_route(
        host.ctx, agent=host.ctx.agent, query=_QUERY, experiences=list(experiences),
        request_id="turn-1", model_reference="ref", reconsiderations=reconsiderations,
    )


def _compose(host):
    tools = toolkit.SymphonyToolkit(host.service, llm_config_provider=lambda: host.selected).get_tools()
    return next(tool for tool in tools if tool.card.name == "symphony_compose_graph")


@pytest.mark.asyncio
async def test_declined_mixed_selection_keeps_only_ordinary_required_skills(host):
    host.ctx.extra["run_context"]["extra"]["skills"] = ["other-pack", "reviewer"]
    view = await toolkit.SymphonyToolkit.planning_context(host.ctx)
    assert view["required_skill_ids"] == ["reviewer"]
    assert [item["id"] for item in view["skills"]] == ["writer", "reviewer"]
    assert "experiences" not in view


@pytest.mark.asyncio
async def test_unavailable_member_does_not_trigger_preflight(host, monkeypatch):
    host.skills.pop(1)
    plan = AsyncMock()
    monkeypatch.setattr(host.service, "plan", plan)
    result = await _preflight(host)
    assert result["success"] is False
    plan.assert_not_awaited()


@pytest.mark.asyncio
async def test_older_sdk_keeps_ordinary_compose_and_skips_preflight(host, monkeypatch):
    monkeypatch.delattr(core_symphony, "PreparedRoute", raising=False)
    plan = AsyncMock(return_value=core_symphony.OrchestrationPlan({
        "execution_route": {"strategy": "direct_answer", "requires_planning": False},
    }))
    runtime = SimpleNamespace(orchestration=SimpleNamespace(plan=plan), aclose=AsyncMock())
    monkeypatch.setattr(host.service, "_runtime_for", lambda *args, **kwargs: runtime)
    assert (await _preflight(host))["reason"] == "experience_routing_unsupported"
    plan.assert_not_awaited()
    result = await toolkit.SymphonyToolkit(host.service, llm_config_provider=lambda: host.selected).plan(_QUERY)
    assert result == {"success": True}
    assert not {"defer_planning", "prepared_route"}.intersection(plan.await_args.kwargs)


@_WITH_DEFER
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["disabled_member", "over_budget"])
async def test_last_candidate_lost_before_routing_keeps_planning_on_demand(host, monkeypatch, case):
    experience = dict(_EXPERIENCE)
    if case == "over_budget":
        experience["do_not_use"] = "x" * 5000
    else:
        monkeypatch.setattr(service, "load_execution_disabled_skills", lambda **kwargs: ["writer"])
    plan = AsyncMock()
    runtime = SimpleNamespace(orchestration=SimpleNamespace(plan=plan), aclose=AsyncMock())
    monkeypatch.setattr(host.service, "_runtime_for", lambda *args, **kwargs: runtime)
    result = await _preflight(host, experiences=[experience])
    assert result["reason"] == "no_visible_experience"
    plan.assert_not_awaited()


@_WITH_DEFER
@pytest.mark.asyncio
async def test_discovery_switch_off_allows_only_an_ordinary_reconsideration(host, monkeypatch):
    raw = host.config.model_dump()
    raw["orchestration"]["experience"]["enabled"] = False
    disabled = type(host.config).model_validate(raw)
    monkeypatch.setattr(service, "load_symphony_config", lambda: disabled)
    calls = []

    async def invoke(messages, **kwargs):
        calls.append(json.loads(messages[-1]["content"]))
        return SimpleNamespace(content=json.dumps({"strategy": "direct_answer", "reason": "Explain the report"}))

    monkeypatch.setattr(service, "model_from_config", lambda _: SimpleNamespace(invoke=invoke))
    assert (await _preflight(host))["reason"] == "experience_routing_disabled"
    assert not calls
    result = await _preflight(host, experiences=[], reconsiderations=1)
    assert result["success"], result
    assert result["execution_route"]["reconsiderations"] == 1
    assert len(calls) == 1
    assert "experiences" not in calls[0]["context"]
    assert {item["id"] for item in calls[0]["context"]["skills"]} == {"writer", "reviewer"}


@_WITH_DEFER
@pytest.mark.asyncio
@pytest.mark.parametrize("strategy", ["compose_experience", "single_capability", "capability_workflow"])
async def test_deferred_decision_is_private_and_reused_only_in_scope(host, monkeypatch, strategy):
    calls = []

    async def invoke(messages, **kwargs):
        request = json.loads(messages[-1]["content"])
        calls.append(request)
        choice = {"strategy": strategy, "reason": "Coverage"}
        if strategy == "compose_experience":
            choice["experience_id"] = "release-pack"
        else:
            choice["skill_ids"] = ["writer"] if strategy == "single_capability" else ["writer", "reviewer"]
        return SimpleNamespace(content=json.dumps(choice))

    def model_for(config):
        assert config is host.selected
        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(service, "model_from_config", model_for)
    status = AsyncMock(side_effect=AssertionError("Deferred routing must not prepare a graph"))
    monkeypatch.setattr(host.service, "graph_status", status)
    result = await _preflight(host)
    assert result["success"], result
    assert result["execution_route"]["strategy"] == strategy
    assert "planned_graph" not in result
    status.assert_not_awaited()
    assert len(calls) == 1
    assert calls[0]["operation"] == "task_routing"
    view = calls[0]["context"]
    assert [item["id"] for item in view["experiences"]] == ["release-pack"]
    assert {item["id"] for item in view["skills"]} == {"writer", "reviewer"}
    assert "Private execution instructions" not in json.dumps(view)
    if strategy == "compose_experience":
        assert result["execution_route"]["experience_id"] == "release-pack"
        assert result["_prepared_route"] is None
    elif strategy == "capability_workflow":
        assert result["execution_route"]["requires_planning"] is True
        assert isinstance(result["_prepared_route"], core_symphony.PreparedRoute)
    elif strategy == "single_capability":
        host.ctx.inputs = ToolCallInputs(tool_name="symphony_compose_graph")
        setattr(host.ctx, toolkit.PREPARED_ROUTE_ATTR, result["_prepared_route"])
        setattr(host.ctx, toolkit.ROUTE_REQUEST_ID_ATTR, "turn-1")
        compose = _compose(host)
        assert not {"prepared_route", "defer_planning", "experiences"}.intersection(
            compose.card.input_params["properties"],
        )
        with pytest.raises(ValidationError):
            await compose.invoke({
                "query": _QUERY, "prepared_route": {"strategy": "compose_experience"},
                "experiences": [_EXPERIENCE], "defer_planning": True,
            }, _tool_callback_context=host.ctx)
        reply = await compose.invoke({"query": _QUERY}, _tool_callback_context=host.ctx)
        assert reply == {"success": True}
        assert len(calls) == 1
        setattr(host.ctx, toolkit.ROUTE_REQUEST_ID_ATTR, "turn-2")
        reply = await compose.invoke({"query": _QUERY}, _tool_callback_context=host.ctx)
        assert reply == {"success": True}
        assert len(calls) == 2
        assert "experiences" not in calls[-1]["context"]
