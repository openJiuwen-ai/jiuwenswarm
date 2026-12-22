# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Team member assembly for the external-memory rail (``swarm.team_external_memory``).

Covers the rail-name projection, the gate chain, the role folding policy
(leader reports / members search-only), the identity keys (``thread_id`` only
for ``officeace_cloud``) and the facade's behaviour contract itself.

Keeps imports narrow so the suite does not depend on interface_deep / RSI.
"""

from __future__ import annotations

import importlib
import sys
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from jiuwenswarm.agents.swarm import SwarmBuildContext, register_swarm_providers
from jiuwenswarm.agents.swarm import registry
from jiuwenswarm.agents.swarm.config_specs import (
    _CODE_RAIL_NAMES,
    _COMMON_RAIL_NAMES,
    build_member_capability_specs,
)
from jiuwenswarm.agents.swarm.providers import external_memory

_CFG_MOD = "jiuwenswarm.agents.harness.common.memory.external_memory_config"
_BUILDER_MOD = "jiuwenswarm.agents.harness.common.memory.external_memory_builder"

_SPAN_CONTEXT_MODULE = "openjiuwen.extensions.observability.span_context"
_NATIVE_MEMORY_SCOPE = "openjiuwen.harness.observability.rail.memory"

try:
    from openjiuwen.extensions.observability.span_context import MEMORY_TRACER_NAME
except ImportError:
    MEMORY_TRACER_NAME = _NATIVE_MEMORY_SCOPE


class _FakeProvider:
    """Records sync / prefetch calls; every other method is a stub."""

    def __init__(self) -> None:
        self.sync_calls: list[tuple[str, str]] = []
        self.prefetch_calls: list[str] = []
        self.shutdown_called = False
        self.initialized = False

    @property
    def name(self) -> str:
        return "fake"

    def is_available(self) -> bool:
        return True

    async def initialize(self, **kwargs: Any) -> None:
        self.initialized = True

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return [{"name": "external_memory_search", "parameters": {}}]

    async def handle_tool_call(self, tool_name: str, args: dict) -> str:
        return "{}"

    def system_prompt_block(self) -> str:
        return ""

    async def prefetch(self, query: str, **kwargs: Any) -> str:
        self.prefetch_calls.append(query)
        return "recalled"

    async def sync_turn(self, user_msg: str, assistant_msg: str, **kwargs: Any) -> None:
        self.sync_calls.append((user_msg, assistant_msg))

    async def shutdown(self) -> None:
        self.shutdown_called = True


def _patch_gates(
    monkeypatch: pytest.MonkeyPatch,
    *,
    external: bool = True,
    team: bool = True,
    leader_sync: bool = True,
    leader_prefetch: bool = False,
    member_prefetch: bool = False,
    provider: str = "officeace_cloud",
) -> None:
    monkeypatch.setattr(
        f"{_CFG_MOD}.is_external_memory_enabled", lambda _config=None: external
    )
    monkeypatch.setattr(
        f"{_CFG_MOD}.is_team_external_memory_enabled", lambda _config=None: team
    )
    monkeypatch.setattr(
        f"{_CFG_MOD}.team_leader_sync_enabled", lambda _config=None: leader_sync
    )
    monkeypatch.setattr(
        f"{_CFG_MOD}.team_leader_prefetch_enabled", lambda _config=None: leader_prefetch
    )
    monkeypatch.setattr(
        f"{_CFG_MOD}.team_member_prefetch_enabled", lambda _config=None: member_prefetch
    )
    monkeypatch.setattr(
        f"{_CFG_MOD}.get_external_memory_config",
        lambda _config=None: {
            "provider": provider,
            "user_id": "user-1",
            "scope_id": "scope-1",
            "allowed_plugins": [],
            "team": {},
        },
    )


def _patch_builder(monkeypatch: pytest.MonkeyPatch, provider: Any) -> None:
    monkeypatch.setattr(
        f"{_BUILDER_MOD}.build_memory_provider",
        lambda _config=None, session_id=None: provider,
    )


def _ctx(**kwargs: Any) -> SwarmBuildContext:
    kwargs.setdefault("config", {"stub": True})
    kwargs.setdefault("session_id", "sess-1")
    return SwarmBuildContext(**kwargs)


@pytest.fixture
def memory_tracer(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Rail 在调用插件方法期间激活的记忆追踪器 Span。"""
    try:
        module = importlib.import_module(_SPAN_CONTEXT_MODULE)
    except ImportError:
        module = ModuleType(_SPAN_CONTEXT_MODULE)
        monkeypatch.setitem(sys.modules, _SPAN_CONTEXT_MODULE, module)
    monkeypatch.setattr(
        module, "MEMORY_TRACER_NAME", MEMORY_TRACER_NAME, raising=False
    )
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        yield SimpleNamespace(
            exporter=exporter,
            tracer=provider.get_tracer(MEMORY_TRACER_NAME),
            other=provider.get_tracer("plugin.tracer"),
        )
    finally:
        provider.shutdown()


def _skip_events(exporter: InMemorySpanExporter) -> list[tuple[str, dict[str, Any]]]:
    return [
        (span.name, dict(event.attributes))
        for span in exporter.get_finished_spans()
        for event in span.events
        if event.name == "jiuwen.memory.skipped"
    ]


# ---------------------------------------------------------------------------
# Rail-name projection
# ---------------------------------------------------------------------------


def test_team_external_memory_in_common_and_code_rail_names() -> None:
    assert registry.TEAM_EXTERNAL_MEMORY in _COMMON_RAIL_NAMES
    assert registry.TEAM_EXTERNAL_MEMORY in _CODE_RAIL_NAMES
    assert registry.TEAM_EXTERNAL_MEMORY == "swarm.team_external_memory"


@pytest.mark.parametrize(
    ("mode", "role"),
    [
        ("team", "leader"),
        ("team", "teammate"),
        ("code.team", "leader"),
        ("code.team", "teammate"),
        ("team.plan", "leader"),
    ],
)
def test_team_external_memory_declared_for_team_profiles(mode: str, role: str) -> None:
    rails_specs, _ = build_member_capability_specs({}, mode, role)
    rail_names = {spec.type for spec in rails_specs}
    assert registry.TEAM_EXTERNAL_MEMORY in rail_names


# ---------------------------------------------------------------------------
# Gate chain — any miss returns None (zero residue)
# ---------------------------------------------------------------------------


def test_provider_returns_none_when_external_memory_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_swarm_providers()
    _patch_gates(monkeypatch, external=False)
    _patch_builder(monkeypatch, _FakeProvider())
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))
    assert rail is None


def test_provider_returns_none_when_team_section_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_swarm_providers()
    _patch_gates(monkeypatch, team=False)
    _patch_builder(monkeypatch, _FakeProvider())
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))
    assert rail is None


def test_provider_returns_none_when_builder_yields_no_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_swarm_providers()
    _patch_gates(monkeypatch)
    _patch_builder(monkeypatch, None)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))
    assert rail is None


# ---------------------------------------------------------------------------
# Role folding — leader reports, members search-only
# ---------------------------------------------------------------------------


async def test_member_mount_folds_sync_and_prefetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_swarm_providers()
    from openjiuwen.harness.rails import ExternalMemoryRail
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    _patch_gates(monkeypatch, member_prefetch=False)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="teammate"))

    assert isinstance(rail, ExternalMemoryRail)
    assert isinstance(rail._provider, TeamScopedProviderFacade)
    assert rail._provider.inner is fake

    # sync_turn is a no-op: members never report leader-dispatched task prompts.
    await rail._provider.sync_turn("task prompt", "task result")
    assert fake.sync_calls == []
    # prefetch disabled by default: no external recall per member turn.
    assert await rail._provider.prefetch("query") == ""
    assert fake.prefetch_calls == []


async def test_member_prefetch_enabled_delegates_prefetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_swarm_providers()
    fake = _FakeProvider()
    _patch_gates(monkeypatch, member_prefetch=True)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="teammate"))

    assert await rail._provider.prefetch("query") == "recalled"
    assert fake.prefetch_calls == ["query"]
    # Prefetch on does not turn sync on for members.
    await rail._provider.sync_turn("task prompt", "task result")
    assert fake.sync_calls == []


async def test_leader_mount_keeps_raw_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    register_swarm_providers()
    from openjiuwen.harness.rails import ExternalMemoryRail
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    _patch_gates(monkeypatch, leader_sync=True)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))

    assert isinstance(rail, ExternalMemoryRail)
    # N2 修复后 leader 也经 facade（allow_sync=True）——内部消息过滤需要包住 leader。
    assert isinstance(rail._provider, TeamScopedProviderFacade)
    assert rail._provider.inner is fake
    assert rail._provider._allow_sync is True
    # Leader prefetch 默认关（leader_prefetch=false）——工具恒可用但自动召回默认不注入。
    assert rail._provider._allow_prefetch is False
    # leader 的正常上报路径不受影响。
    await rail._provider.sync_turn("u", "a")
    assert fake.sync_calls == [("u", "a")]


def test_leader_sync_disabled_folds_facade(monkeypatch: pytest.MonkeyPatch) -> None:
    register_swarm_providers()
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    _patch_gates(monkeypatch, leader_sync=False)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))

    assert isinstance(rail._provider, TeamScopedProviderFacade)
    assert rail._provider.inner is fake
    assert rail._provider._allow_sync is False


# ---------------------------------------------------------------------------
# N2 — internal team messages are never reported / never used as prefetch query
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "internal_prefix",
    [
        '<team-inbound from="quality-engineer" message_id="x" type="direct">done</team-inbound>',
        '<team-event kind="task-board">\nboard\n</team-event>',
        "本轮团队讨论已收束。请基于以下成员最终汇报，仅向用户综合总结一次。\n成员最终汇报：",
        "The team debate has converged. Synthesize the following final reports; do not invite members again.",
    ],
)
async def test_internal_team_messages_never_reported(
    monkeypatch: pytest.MonkeyPatch, internal_prefix: str
) -> None:
    register_swarm_providers()
    fake = _FakeProvider()
    _patch_gates(monkeypatch, leader_sync=True)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))

    # 内部消息驱动的 leader invoke：sync_turn 不上报、prefetch 不外呼。
    await rail._provider.sync_turn(internal_prefix, "final summary")
    assert fake.sync_calls == []
    assert await rail._provider.prefetch(internal_prefix) == ""
    assert fake.prefetch_calls == []
    # 同一 facade 上正常用户文本仍照常上报/检索。
    await rail._provider.sync_turn("正常用户消息", "回答")
    assert fake.sync_calls == [("正常用户消息", "回答")]


async def test_member_facade_also_filters_internal_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=True, allow_sync=False)
    # 成员恒不上报（allow_sync=False 优先于内部过滤），内部 prefetch 同样被过滤。
    await facade.sync_turn('<team-inbound from="leader">task</team-inbound>', "r")
    assert fake.sync_calls == []
    assert await facade.prefetch('<team-event kind="task-board">') == ""
    assert fake.prefetch_calls == []


# ---------------------------------------------------------------------------
# 收束轮上报（N2 增强）：finalization → 替换 user_msg 为缓存的真实用户文本
# ---------------------------------------------------------------------------


async def test_finalization_sync_replaces_user_msg_with_cached_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """收束轮 assistant_msg（最终汇总）不丢弃——用缓存的用户文本替换收束提示后上报。"""
    register_swarm_providers()
    fake = _FakeProvider()
    _patch_gates(monkeypatch, leader_sync=True)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))

    # 用户轮 sync → 正常上报 + 缓存更新（prefetch 默认关，缓存来自 sync 路径）
    await rail._provider.sync_turn("我的名字叫奥特曼", "知道了")
    assert fake.sync_calls == [("我的名字叫奥特曼", "知道了")]
    assert rail._provider._last_human_query == "我的名字叫奥特曼"

    # 收束轮 → user_msg 替换为缓存的用户文本，assistant_msg 保留最终汇总
    final_prompt = "本轮团队讨论已收束。请基于以下成员最终汇报，仅向用户综合总结一次。\n成员最终汇报："
    final_summary = "5位成员全部收回。汇总：名字是奥特曼，爱好打王者荣耀。"
    await rail._provider.sync_turn(final_prompt, final_summary)
    # 收束轮报的是 (缓存用户文本, 最终汇总)，不是 (收束提示, 最终汇总)
    assert fake.sync_calls[-1] == ("我的名字叫奥特曼", final_summary)
    # 收束提示文本绝不出现在 sync 调用中
    assert all(prompt not in [c[0] for c in fake.sync_calls] for prompt in [final_prompt])


async def test_finalization_no_cached_query_skips_safely(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """防御：缓存为空时收束轮跳过而非用空串上报（宁缺勿错）。"""
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=False, allow_sync=True)
    # allow_sync=True 但 prefetch=False → 缓存从未被填充
    assert facade._last_human_query == ""
    await facade.sync_turn("本轮团队讨论已收束。请基于以下成员最终汇报", "最终汇总")
    assert fake.sync_calls == []  # 防御性跳过


async def test_no_cross_turn_query_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """串扰防范：轮 2 的用户文本覆盖轮 1 的缓存，收束时取本轮而非上一轮。"""
    register_swarm_providers()
    fake = _FakeProvider()
    _patch_gates(monkeypatch, leader_sync=True)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="leader"))

    # 轮 1：用户消息 A → sync 更新缓存（prefetch 默认关，缓存来自 sync 路径）
    await rail._provider.sync_turn("第一轮的用户消息A", "第一轮回复A")
    assert rail._provider._last_human_query == "第一轮的用户消息A"

    # 轮 2：用户消息 B（sync 覆盖缓存）
    await rail._provider.sync_turn("第二轮的用户消息B", "第二轮中间回复B")
    assert rail._provider._last_human_query == "第二轮的用户消息B"

    # 轮 2 收束：应该用 B 而非 A
    await rail._provider.sync_turn(
        "本轮团队讨论已收束。请基于以下成员最终汇报", "第二轮最终汇总"
    )
    assert fake.sync_calls[-1] == ("第二轮的用户消息B", "第二轮最终汇总")
    # 收束轮的上报绝不包含轮 1 的消息
    assert fake.sync_calls[-1][0] != "第一轮的用户消息A"


# ---------------------------------------------------------------------------
# Identity keys — mirror the single-agent builder policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "expect_thread_id"),
    [
        ("officeace_cloud", "t-123"),
        ("mem0", None),
    ],
)
def test_thread_id_forwarded_only_for_officeace(
    monkeypatch: pytest.MonkeyPatch, provider: str, expect_thread_id: str | None
) -> None:
    register_swarm_providers()
    fake = _FakeProvider()
    _patch_gates(monkeypatch, provider=provider)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail(
        {}, _ctx(role="leader", request_metadata={"thread_id": "t-123"})
    )

    assert rail is not None
    assert rail._thread_id == expect_thread_id
    # session_id is likewise per-session only for officeace_cloud.
    assert rail._session_id == ("sess-1" if provider == "officeace_cloud" else "__default__")


# ---------------------------------------------------------------------------
# Facade behaviour contract
# ---------------------------------------------------------------------------


def test_team_rail_builds_without_observability_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """装配层不再向 Rail 或包装类注入任何观测对象。"""
    from openjiuwen.harness import rails

    class StrictRail:
        def __init__(self, provider, *, user_id, scope_id, session_id, thread_id):
            self.provider = provider
            self.user_id = user_id
            self.scope_id = scope_id
            self.session_id = session_id
            self.thread_id = thread_id

    monkeypatch.setattr(rails, "ExternalMemoryRail", StrictRail)
    fake = _FakeProvider()
    _patch_gates(monkeypatch)
    _patch_builder(monkeypatch, fake)
    rail = external_memory._build_team_external_memory_rail({}, _ctx(role="teammate"))

    assert rail is not None
    assert rail.provider.inner is fake
    assert not hasattr(rail.provider, "supports_memory_observability")


async def test_policy_skip_reports_why_without_calling_the_plugin(
    memory_tracer: Any,
) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    fake.prefetch = AsyncMock()
    fake.sync_turn = AsyncMock()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=False, allow_sync=False)
    with memory_tracer.tracer.start_as_current_span("search_memory"):
        assert await facade.prefetch("private query") == ""
        assert await facade.prefetch("<team-inbound>") == ""
    with memory_tracer.tracer.start_as_current_span("jiuwen.memory.sync_turn"):
        await facade.sync_turn("private query", "private response")

    assert _skip_events(memory_tracer.exporter) == [
        ("search_memory", {"jiuwen.memory.prefetch_disabled": True}),
        ("search_memory", {"jiuwen.memory.internal_message": True}),
        ("jiuwen.memory.sync_turn", {"jiuwen.memory.sync_disabled": True}),
    ]
    fake.prefetch.assert_not_called()
    fake.sync_turn.assert_not_called()


async def test_policy_skip_reports_missing_user_message_on_finalization(
    memory_tracer: Any,
) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=False, allow_sync=True)
    with memory_tracer.tracer.start_as_current_span("jiuwen.memory.sync_turn"):
        await facade.sync_turn("本轮团队讨论已收束。请基于以下成员最终汇报", "最终汇总")
        await facade.sync_turn('<team-event kind="task-board">', "收到")

    assert _skip_events(memory_tracer.exporter) == [
        ("jiuwen.memory.sync_turn", {"jiuwen.memory.missing_user_message": True}),
        ("jiuwen.memory.sync_turn", {"jiuwen.memory.internal_message": True}),
    ]
    assert fake.sync_calls == []


async def test_policy_skip_requires_matching_memory_operation(
    memory_tracer: Any,
) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=False, allow_sync=False)
    # 无当前 Span、非记忆追踪器、操作名不符、Span 已结束——都不采集，策略不变。
    assert await facade.prefetch("q") == ""
    with memory_tracer.other.start_as_current_span("search_memory"):
        assert await facade.prefetch("q") == ""
    with memory_tracer.tracer.start_as_current_span("tool.external_memory_search"):
        assert await facade.prefetch("q") == ""
    ended = memory_tracer.tracer.start_span("search_memory")
    ended.end()
    with trace.use_span(ended, end_on_exit=False):
        assert await facade.prefetch("q") == ""
    await facade.sync_turn("u", "a")

    assert _skip_events(memory_tracer.exporter) == []
    assert fake.prefetch_calls == []
    assert fake.sync_calls == []


async def test_policy_skip_survives_sdk_without_memory_tracer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    monkeypatch.setitem(
        sys.modules,
        "openjiuwen.extensions.observability.span_context",
        ModuleType("openjiuwen.extensions.observability.span_context"),
    )
    fake = _FakeProvider()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=False, allow_sync=False)

    assert await facade.prefetch("q") == ""
    await facade.sync_turn("u", "a")
    assert fake.prefetch_calls == []
    assert fake.sync_calls == []


async def test_facade_delegates_tool_face_and_lifecycle() -> None:
    from jiuwenswarm.agents.harness.common.memory.team_provider_facade import (
        TeamScopedProviderFacade,
    )

    fake = _FakeProvider()
    facade = TeamScopedProviderFacade(fake, allow_prefetch=True, allow_sync=True)

    assert facade.name == "fake"
    assert facade.is_available() is True
    assert facade.get_tool_schemas() == fake.get_tool_schemas()
    assert facade.system_prompt_block() == fake.system_prompt_block()
    assert await facade.handle_tool_call("external_memory_search", {}) == "{}"

    await facade.initialize()
    assert fake.initialized is True
    await facade.sync_turn("u", "a")
    assert fake.sync_calls == [("u", "a")]
    await facade.prefetch("q")
    assert fake.prefetch_calls == ["q"]
    await facade.shutdown()
    assert fake.shutdown_called is True
