# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit and integration tests for JiuwenSwarm ``rail.register`` wiring."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

import pytest
from agent_gateway.common.mode_matrix import (
    NEW_TEAM_CODE_NORMAL,
    NEW_TEAM_CODE_PLAN,
    NEW_TEAM_DESIGN,
    TEAM_PLAN_CODE_MODE,
)
from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel
from openjiuwen.core.events.builtins.event_types.rail_register import (
    RAIL_REGISTER,
    RailEntry,
)
from openjiuwen.core.events.types import OPS_BUILD_EVENT_TYPE
from openjiuwen.core.foundation.llm.model import Model
from openjiuwen.core.foundation.llm.schema.config import (
    ModelClientConfig,
    ModelRequestConfig,
)
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.single_agent.rail.base import AgentRail
from openjiuwen.harness.schema.build_context import BuildContext
from openjiuwen.harness.schema.deep_agent_spec import (
    DeepAgentSpec,
    ModelSpec,
    RailSpec,
    register_rail_provider,
)

from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.server.runtime.agent_adapter.permission_rail_group import (
    PermissionRailGroup,
)
from jiuwenswarm.server.runtime.agent_adapter.rail_registration import (
    build_rail_registration_meta,
    resolve_rail_profile,
    resolve_rail_registration_bus,
)


class _DummyRail(AgentRail):
    def __init__(self, name: str, priority: int = 50) -> None:
        super().__init__()
        self.name = name
        self.priority = priority
        self.init_calls = 0

    def init(self, agent) -> None:
        del agent
        self.init_calls += 1

    def uninit(self, agent) -> None:
        del agent


def _fake_model() -> Model:
    return Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="sk-fake",
            api_base="https://api.example.com/v1",
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model="gpt-4o-mini"),
    )


async def _build_bus() -> ExtensionEventBus:
    bus = ExtensionEventBus()
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    return bus


def test_supports_rail_registration_event_true_on_local_v2_core() -> None:
    """V-11: Local agent-core v2 exposes the full rail.register bridge."""
    assert registry.supports_rail_registration_event() is True


def test_supports_rail_registration_event_downgrades_when_missing() -> None:
    """V-11: Capability probe returns False if DeepAgent hooks are absent."""
    with patch("openjiuwen.harness.deep_agent.DeepAgent.apply_pending_rails_for_reload", None):
        assert registry.supports_rail_registration_event() is False


@pytest.mark.parametrize(
    ("mode", "is_code", "expected"),
    [
        ("agent", False, "work"),
        ("agent.work.normal", False, "work"),
        ("code", False, "code"),
        ("code.plan", False, "code"),
        ("agent.code.normal", False, "code"),
        ("ptc", True, "code"),
        ("team", False, "team"),
        ("team.normal", False, "team"),
        ("code.team", False, "team_code"),
        (TEAM_PLAN_CODE_MODE, False, "team_code"),
        (NEW_TEAM_CODE_NORMAL, False, "team_code"),
        (NEW_TEAM_CODE_PLAN, False, "team_code"),
        (NEW_TEAM_DESIGN, False, "design"),
        ("team.design.custom", False, "design"),
    ],
)
def test_resolve_rail_profile_mapping(mode: str, is_code: bool, expected: str) -> None:
    """Profile resolver maps fine-grained modes into the 5 canonical profiles."""
    assert resolve_rail_profile(mode, is_code_agent=is_code) == expected


def test_resolve_rail_registration_bus_skips_eval_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """V-10: eval mode disables rail.register unconditionally."""
    monkeypatch.setenv("JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY", "1")
    assert resolve_rail_registration_bus() is None


def test_resolve_rail_registration_bus_returns_none_when_unsupported() -> None:
    """V-11: Rolling upgrade fallback returns None when capability probe fails."""
    with (
        patch.object(registry, "supports_rail_registration_event", return_value=False),
        patch("openjiuwen.core.runner.Runner.get_extension_bus", return_value=object()),
    ):
        assert resolve_rail_registration_bus(eval_mode=False) is None


def test_build_rail_registration_meta_includes_role() -> None:
    """Metadata mapping carries profile, raw mode, and role."""
    meta = build_rail_registration_meta(NEW_TEAM_CODE_NORMAL, role="leader")
    assert meta == {
        "profile": "team_code",
        "mode": NEW_TEAM_CODE_NORMAL,
        "role": "leader",
    }


@pytest.mark.asyncio
async def test_deep_agent_spec_team_profile_and_role_forwarding(tmp_path) -> None:
    """V-09: DeepAgentSpec forwards extension_bus, profile, mode, and BuildContext.role."""
    provider_name = "test.swarm_rail_register_dummy"
    host_rail = _DummyRail("team_host_rail", priority=70)
    ext_rail = _DummyRail("team_ext_rail", priority=40)

    def _build_dummy(params, context):
        del params, context
        return [host_rail]

    register_rail_provider(provider_name, _build_dummy)
    bus = await _build_bus()
    seen: list[tuple[str, str, str, str]] = []

    async def handler(event: Event, ops, event_next):
        del ops
        inp = event.event_input
        seen.append((inp.profile, inp.mode, inp.role, inp.phase))
        entries = (
            *inp.rails,
            RailEntry(
                name=ext_rail.name,
                rail_type=type(ext_rail).__name__,
                rail=ext_rail,
                protected=False,
            ),
        )
        return await event_next(Event(event.event_type, replace(inp, rails=entries)))

    bus.register_event_handler(
        RAIL_REGISTER,
        handler,
        {"profile": "team_code", "role": "teammate", "phase": "init"},
        HandlerLevel.USER,
    )

    spec = DeepAgentSpec(
        model=ModelSpec(
            model_client_config=ModelClientConfig(
                client_provider="OpenAI",
                api_key="sk-fake",
                api_base="https://api.example.com/v1",
                verify_ssl=False,
            ),
            model_config=ModelRequestConfig(model="gpt-4o-mini"),
        ),
        card=AgentCard(id="member-1", name="member-1"),
        rails=[RailSpec(type=provider_name)],
        rail_registration_mode=registry.RAIL_REGISTRATION_MODE,
        rail_registration_meta=build_rail_registration_meta("code.team", role=""),
        enable_security_rail=False,
        enable_model_anomaly_detection_rail=False,
        enable_tool_resilience_rail=False,
        auto_create_workspace=False,
    )
    ctx = BuildContext(
        language="cn",
        role="teammate",
        extension_bus=bus,
        extras={"_parent_model": _fake_model()},
    )
    agent = spec.build(ctx)
    await agent.ensure_initialized()

    assert seen == [("team_code", "code.team", "teammate", "init")]
    assert host_rail.init_calls == 1
    assert ext_rail.init_calls == 1


@pytest.mark.asyncio
async def test_permission_rail_group_coexists_with_rail_register(tmp_path) -> None:
    """V-12: Protected permission rails stay intact and pass PermissionRailGroup.verify()."""
    from openjiuwen.harness.factory import create_deep_agent
    from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail

    from jiuwenswarm.agents.harness.common.rails import (
        JiuSwarmStreamEventRail,
        StructuredAskUserRail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
        RootPermissionQueue,
    )

    bus = await _build_bus()
    queue = RootPermissionQueue()
    permission_rail = PermissionInterruptRail()
    stream_rail = JiuSwarmStreamEventRail()
    ask_rail = StructuredAskUserRail()
    ext_rail = _DummyRail("ext_observer", priority=30)

    group = PermissionRailGroup(
        permission_rail=permission_rail,
        root_permission_queue_rail=None,
        root_context_rail=None,
        root_permission_completion_rail=None,
        stream_event_rail=stream_rail,
        ask_user_rail=ask_rail,
    )
    host_rails = group.rails()

    async def handler(event: Event, ops, event_next):
        del ops
        entries = (
            *event.event_input.rails,
            RailEntry(
                name=ext_rail.name,
                rail_type=type(ext_rail).__name__,
                rail=ext_rail,
                protected=False,
            ),
        )
        return await event_next(Event(event.event_type, replace(event.event_input, rails=entries)))

    bus.register_event_handler(
        RAIL_REGISTER,
        handler,
        {"profile": "work"},
        HandlerLevel.USER,
    )

    agent = create_deep_agent(
        model=_fake_model(),
        card=AgentCard(id="perm-test", name="perm-test"),
        rails=host_rails,
        workspace=str(tmp_path),
        enable_task_loop=False,
        auto_create_workspace=False,
        enable_read_image_multimodal=False,
        enable_security_rail=False,
        enable_model_anomaly_detection_rail=False,
        enable_tool_resilience_rail=False,
        extension_bus=bus,
        rail_registration_mode="event",
        rail_registration_meta=build_rail_registration_meta("agent.work.normal"),
    )
    await agent.ensure_initialized()

    group.verify(agent, smart=False, queue=queue, sys_operation=None)
    assert agent.is_registered_rail(ext_rail)
    assert ext_rail.init_calls == 1
