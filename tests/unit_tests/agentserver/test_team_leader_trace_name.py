# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from openjiuwen.agent_teams.observability.rail import TeamObservabilityRail
from openjiuwen.agent_teams.schema.team import TeamRole
from openjiuwen.core.common.run_context import normalize_run_context
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, TaskIterationInputs
from openjiuwen.extensions.observability.semconv import AT_MEMBER_NAME, GEN_AI_AGENT_NAME
from openjiuwen.extensions.observability.span_context import bind_root_span_context
from openjiuwen.harness.observability.rail import AgentObservabilityRail

from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.config_specs import build_member_capability_specs
from jiuwenswarm.agents.swarm.providers.member_rails import _build_team_leader_trace_name_rail
from jiuwenswarm.common.request_ext import TRACE_AGENT_NAME_KEY
from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _team_input_run_context


def _request(name="需求助手", *, bot="selected", channel="web"):
    return SimpleNamespace(
        metadata={"routing": {"bot_id": "selected"}, "ext": {TRACE_AGENT_NAME_KEY: {"bot_id": bot, "name": name}}},
        channel_id=channel, params={"agent_name": "from-body"}, session_id="session", request_id="turn",
    )


@pytest.mark.parametrize("mode", ["team.work.normal", "team.code.normal", "team.code.plan", "team.design"])
@pytest.mark.parametrize("edition", ["personal", "enterprise"])
def test_only_enterprise_team_leaders_mount_display_name(monkeypatch, mode, edition):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    for role in ("leader", "teammate"):
        rails, _ = build_member_capability_specs({}, mode, role)
        assert (registry.TEAM_LEADER_TRACE_NAME in {r.type for r in rails}) == (
            edition == "enterprise" and role == "leader"
        )


@pytest.mark.parametrize("request_args", [{"bot": "other"}, {"channel": "cron"}, {"name": " "}, {"name": "x" * 129}])
def test_unverified_name_leaves_legacy_input_context_empty(monkeypatch, request_args):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    assert _team_input_run_context(_request(**request_args), include_messaging_route=False) is None


@pytest.mark.asyncio
async def test_exported_leader_teammate_and_delegated_agent_names(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    generic = AgentObservabilityRail(tracer=tracer)
    team = TeamObservabilityRail()
    display = _build_team_leader_trace_name_rail({}, SimpleNamespace(role="leader"))
    assert team.priority > display.priority > generic.priority
    assert _build_team_leader_trace_name_rail({}, SimpleNamespace(role="teammate")) is None
    try:
        with tracer.start_span("team.session") as root, bind_root_span_context(root, session_id="session"):
            for role, member, request in (
                (TeamRole.LEADER, "team_leader", _request()),
                (TeamRole.TEAMMATE, "researcher", _request()),
                (None, "file_reader", _request()),
                (TeamRole.LEADER, "team_leader", _request(bot="other")),
                (TeamRole.LEADER, "team_leader", _request("发布助手")),
            ):
                agent = SimpleNamespace(card=SimpleNamespace(name=member, id=member))
                if role:
                    agent.member_name = member
                    agent.role = role
                inputs = TaskIterationInputs(
                    iteration=1, query="hello", loop_event=None,
                    run_context=normalize_run_context(_team_input_run_context(request)),
                )
                ctx = AgentCallbackContext(agent=agent, inputs=inputs)
                if role:
                    await team.before_task_iteration(ctx)
                    await display.before_task_iteration(ctx)
                await generic.before_task_iteration(ctx)
                await generic.after_task_iteration(ctx)
                assert agent.card.name == member
        attrs = [s.attributes for s in exporter.get_finished_spans() if s.name.startswith("agent.")]
        assert [a[GEN_AI_AGENT_NAME] for a in attrs] == [
            "需求助手", "researcher", "file_reader", "team_leader", "发布助手",
        ]
        assert [a.get(AT_MEMBER_NAME) for a in attrs] == [
            "team_leader", "researcher", None, "team_leader", "team_leader",
        ]
    finally:
        provider.shutdown()


@pytest.mark.asyncio
async def test_nested_subagent_span_keeps_its_parent_and_card_name(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer(__name__)
    leader = SimpleNamespace(member_name="team_leader", role=TeamRole.LEADER, card=None)
    child = SimpleNamespace(card=SimpleNamespace(id="review", name="reviewer"))
    run_context = _team_input_run_context(_request(), include_messaging_route=False)
    leader_ctx = AgentCallbackContext(agent=leader, inputs={"run_context": run_context})
    child_ctx = AgentCallbackContext(agent=child)
    leader_rail = AgentObservabilityRail(tracer=tracer)
    child_rail = AgentObservabilityRail(tracer=tracer)
    try:
        with tracer.start_span("team.session") as root, bind_root_span_context(root, session_id="session"):
            await TeamObservabilityRail().before_invoke(leader_ctx)
            display = _build_team_leader_trace_name_rail({}, SimpleNamespace(role="leader"))
            await display.before_invoke(leader_ctx)
            await leader_rail.before_invoke(leader_ctx)
            await child_rail.before_invoke(child_ctx)
            await child_rail.after_invoke(child_ctx)
            await leader_rail.after_invoke(leader_ctx)
        child_span, leader_span, root = exporter.get_finished_spans()
        assert child_span.attributes[GEN_AI_AGENT_NAME] == "reviewer"
        assert leader_span.attributes[GEN_AI_AGENT_NAME] == "需求助手"
        assert child_span.parent.span_id == leader_span.context.span_id
        assert leader_span.parent.span_id == root.context.span_id
    finally:
        provider.shutdown()
