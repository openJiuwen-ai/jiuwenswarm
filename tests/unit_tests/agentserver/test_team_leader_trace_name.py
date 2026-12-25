# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock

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
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter import team_helpers
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.team_helpers import TRACE_AGENT_NAME_KEY, _team_input_run_context


def _request():
    return AgentRequest(
        metadata={"routing": {"bot_id": "selected"}},
        channel_id="web", params={"mode": "team.work.normal", "query": "hello", "agent_name": "from-body"},
        session_id="session", request_id="turn", is_stream=True,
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


@pytest.mark.asyncio
@pytest.mark.parametrize("edition,bot,expected", [
    ("enterprise", "selected", "需求助手"),
    ("enterprise", "other", None),
    ("personal", "selected", None),
])
async def test_team_dispatch_overwrites_untrusted_input(monkeypatch, edition, bot, expected):
    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    adapter = JiuWenSwarmDeepAdapter()
    adapter.mark_as_session_scoped("session")
    adapter._instance = SimpleNamespace()
    adapter._enterprise_config = SimpleNamespace(
        resource_id=bot, instance_agent_resource={"resource_id": bot, "resource_name": "  需求助手  "},
        agent_template={"template_name": "shared-config-template"},
    )
    monkeypatch.setattr(adapter, "_ensure_enterprise_models", AsyncMock())
    monkeypatch.setattr(adapter, "_model_config_error", lambda _: None)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _: None)
    monkeypatch.setattr(adapter, "_apply_model_to_react_agent", lambda *args, **kwargs: None)
    monkeypatch.setattr(adapter, "_write_runtime_state", lambda **kwargs: None)
    seen = []

    async def stream(request, inputs, agent):
        seen.append(inputs.get(TRACE_AGENT_NAME_KEY))
        yield AgentResponseChunk(
            request_id=request.request_id, channel_id=request.channel_id, payload={"event_type": "chat.delta"},
        )

    monkeypatch.setattr(team_helpers, "process_team_message_stream", stream)
    inputs = {"query": "hello", TRACE_AGENT_NAME_KEY: "from-body"}
    chunks = [chunk async for chunk in adapter.process_message_stream_impl(_request(), inputs)]
    assert chunks[-1].payload["event_type"] == "chat.delta"
    assert seen == [expected]


@pytest.mark.parametrize("include_route", [False, True])
def test_trace_name_preserves_the_existing_team_context(include_route):
    request = _request()
    original = _team_input_run_context(request, include_messaging_route=include_route)
    named = _team_input_run_context(request, include_messaging_route=include_route, trace_name="需求助手")
    assert named["extra"].pop(TRACE_AGENT_NAME_KEY) == "需求助手"
    if include_route:
        assert named == original
    else:
        assert original is None
        assert named == {"extra": {}}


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
            for role, member, name in (
                (TeamRole.LEADER, "team_leader", "需求助手"),
                (TeamRole.TEAMMATE, "researcher", "需求助手"),
                (None, "file_reader", "需求助手"),
                (TeamRole.LEADER, "team_leader", None),
                (TeamRole.LEADER, "team_leader", "发布助手"),
            ):
                agent = SimpleNamespace(card=SimpleNamespace(name=member, id=member))
                if role:
                    agent.member_name = member
                    agent.role = role
                inputs = TaskIterationInputs(
                    iteration=1, query="hello", loop_event=None,
                    run_context=normalize_run_context(_team_input_run_context(_request(), trace_name=name)),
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
    run_context = _team_input_run_context(_request(), include_messaging_route=False, trace_name="需求助手")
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
