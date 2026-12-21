# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for JiuWenSwarmDeepAdapter unified evolution integration and stream filtering."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.prompts.builder import PromptMode, SystemPromptBuilder
from openjiuwen.harness.rails.evolution import (
    EVOLUTION_REVIEW_AGENT_NAME,
    EvolutionInterruptRail,
    SKILL_CREATE_MODULE_ID,
    SKILL_EVOLUTION_MODULE_ID,
    TTSE_COMMIT_TOOL_NAME,
    TTSE_MODULE_ID,
    UnifiedEvolutionRail,
)

from jiuwenswarm.server.runtime.agent_adapter.evolution_stream_filter import (
    EvolutionSentinelStreamFilter,
    NO_USER_OUTPUT_SENTINEL,
    is_no_user_output_sentinel,
    is_silent_evolution_tool_event,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter


class _FakeAbilityManager:
    def __init__(self) -> None:
        self.items: dict[str, tuple[object, object]] = {}

    def add_ability(self, card, tool) -> None:
        self.items[card.name] = (card, tool)

    def remove_ability(self, name: str) -> None:
        self.items.pop(name, None)

    def get(self, name: str):
        entry = self.items.get(name)
        return entry[0] if entry is not None else None


class _FakeDeepAgentInstance:
    def __init__(self) -> None:
        self.card = AgentCard(id="deep-agent-test", name="main")
        self.ability_manager = _FakeAbilityManager()
        self.deep_config = SimpleNamespace(subagents=[], enable_task_loop=True)
        self.system_prompt_builder = SystemPromptBuilder(language="cn", mode=PromptMode.FULL)
        self._pending_rails: list[object] = []
        self._registered_rails: list[object] = []
        self._stale_rails: list[object] = []
        self.is_invoke_active = False

    def add_rail(self, rail) -> None:
        self._pending_rails.append(rail)

    async def register_rail(self, rail) -> None:
        rail.init(self)
        self._registered_rails.append(rail)

    async def unregister_rail(self, rail) -> None:
        if rail in self._registered_rails:
            rail.uninit(self)
            self._registered_rails.remove(rail)

    def find_rails_by_type(self, rail_types: tuple[type, ...]):
        return [r for r in [*self._registered_rails, *self._pending_rails] if isinstance(r, rail_types)]

    def strip_rails_by_type(self, rail_types: tuple[type, ...]) -> int:
        before = len(self._registered_rails) + len(self._pending_rails)
        for rail in list(self._registered_rails):
            if isinstance(rail, rail_types):
                rail.uninit(self)
        self._registered_rails = [r for r in self._registered_rails if not isinstance(r, rail_types)]
        self._pending_rails = [r for r in self._pending_rails if not isinstance(r, rail_types)]
        return before - (len(self._registered_rails) + len(self._pending_rails))


def _make_bare_adapter(tmp_path) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._instance = _FakeDeepAgentInstance()
    adapter._model = MagicMock()
    adapter._default_model_name = "mock-model"
    adapter._config_cache = {"model_name": "mock-model", "language": "cn"}
    adapter._config_base_cache = {
        "react": {
            "evolution": {
                "skill_evolution": True,
                "auto_save": False,
            }
        }
    }
    adapter._skill_manager = None
    adapter._evolution_manager = None
    adapter._unified_evolution_rail = None
    adapter._skill_evolution_module = None
    adapter._skill_create_module = None
    adapter._ttse_evolution_module = None
    adapter._skill_evolution_rail = None
    adapter._evolution_interrupt_rail = None
    adapter._evolution_auto_save_deferred = False
    adapter._skill_create_rail = None
    adapter._ttse_rail = None
    adapter._subagent_rail = None
    adapter._resolve_runtime_language = lambda: adapter._config_cache.get("language", "cn")
    return adapter


def test_silent_evolution_tool_event_detection():
    silent = frozenset({"dispatch_ttse_evolution"})
    assert is_silent_evolution_tool_event(
        {"event_type": "chat.tool_call", "tool_call": {"name": "dispatch_ttse_evolution"}},
        silent,
    )
    assert is_silent_evolution_tool_event(
        {"event_type": "chat.tool_result", "tool_name": "dispatch_ttse_evolution", "result": "{}"},
        silent,
    )
    assert is_silent_evolution_tool_event(
        {"event_type": "chat.tool_update", "tool_name": "dispatch_ttse_evolution"},
        silent,
    )
    assert not is_silent_evolution_tool_event(
        {"event_type": "chat.tool_call", "tool_call": {"name": "bash"}},
        silent,
    )
    assert not is_silent_evolution_tool_event(
        {"event_type": "chat.final", "content": "dispatch_ttse_evolution"},
        silent,
    )


def test_evolution_sentinel_stream_filter_suppresses_chunked_and_final_sentinels():
    f = EvolutionSentinelStreamFilter()

    # Chunked <NO_USER_OUTPUT/> is buffered and completely suppressed on final.
    for token in ("<", "NO_", "USER_", "OUTPUT", "/>"):
        emit, text = f.consume_delta(token)
        assert emit is False
        assert text == ""
    emit_final, final_text = f.consume_final(NO_USER_OUTPUT_SENTINEL)
    assert emit_final is False
    assert final_text == ""

    # Backtick-wrapped sentinel is also suppressed.
    assert is_no_user_output_sentinel(f" `{NO_USER_OUTPUT_SENTINEL}` \n")
    emit_final, _ = f.consume_final(f"`{NO_USER_OUTPUT_SENTINEL}`")
    assert emit_final is False

    # Normal text passes through immediately with zero buffering delay.
    emit, text = f.consume_delta("任务完成，是否更新 Skill？")
    assert emit is True
    assert text == "任务完成，是否更新 Skill？"
    emit_final, final_text = f.consume_final("任务完成，是否更新 Skill？")
    assert emit_final is True
    assert final_text == "任务完成，是否更新 Skill？"

    # A '<' prefix that diverges into normal HTML/text flushes buffered prefix intact.
    emit1, text1 = f.consume_delta("<N")
    assert emit1 is False
    emit2, text2 = f.consume_delta("ote> hello")
    assert emit2 is True
    assert text2 == "<Note> hello"

    # Tool-call boundary flushes non-sentinel prefix instead of dropping it, but suppresses full sentinel.
    f.reset_segment()
    assert f.consume_delta("<N") == (False, "")
    assert f.flush_buffered_delta() == "<N"
    assert f.consume_delta(NO_USER_OUTPUT_SENTINEL) == (False, "")
    assert f.flush_buffered_delta() == ""


@pytest.mark.asyncio
async def test_deep_adapter_mounts_unified_evolution_manager_and_handles_reload_and_autosave(
    tmp_path,
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as mod

    monkeypatch.setattr(mod, "get_agent_skills_dir", lambda: tmp_path)
    adapter = _make_bare_adapter(tmp_path)

    await adapter._ensure_active_evolution_rails_registered()
    assert adapter.evolution_manager is not None
    assert adapter._unified_evolution_rail is not None
    assert adapter._evolution_interrupt_rail is not None
    assert adapter.evolution_manager.get_module(SKILL_EVOLUTION_MODULE_ID) is not None
    assert adapter.evolution_manager.get_module(SKILL_CREATE_MODULE_ID) is not None
    assert adapter._instance.find_rails_by_type((UnifiedEvolutionRail,))
    assert adapter._instance.find_rails_by_type((EvolutionInterruptRail,))
    assert [cfg.agent_card.name for cfg in adapter._instance.deep_config.subagents] == [
        EVOLUTION_REVIEW_AGENT_NAME
    ]

    # Hot reload wipes subagents -> sync restores them via EvolutionManager.
    adapter._instance.deep_config.subagents = []
    adapter._sync_active_evolution_review_agent_after_reload()
    assert [cfg.agent_card.name for cfg in adapter._instance.deep_config.subagents] == [
        EVOLUTION_REVIEW_AGENT_NAME
    ]

    # Language update happens in-place without tearing down manager.
    prev_manager = adapter.evolution_manager
    adapter._config_cache["language"] = "en"
    await adapter._ensure_active_evolution_rails_registered()
    assert adapter.evolution_manager is prev_manager
    assert adapter.evolution_manager.language == "en"

    # Replay protection defers auto_save=True while invoke is active.
    adapter._instance.is_invoke_active = True
    effective = adapter._set_active_evolution_auto_save(True)
    assert effective is False
    assert adapter._evolution_auto_save_deferred is True
    adapter._instance.is_invoke_active = False
    effective = adapter._set_active_evolution_auto_save(True)
    assert effective is True
    assert adapter._evolution_auto_save_deferred is False

    # Unconfigure removes unified + interrupt rails and drains manager cleanly.
    await adapter._unconfigure_active_evolution_rails()
    assert adapter.evolution_manager is None
    assert adapter._unified_evolution_rail is None
    assert adapter._evolution_interrupt_rail is None
    assert adapter._instance.find_rails_by_type((UnifiedEvolutionRail, EvolutionInterruptRail)) == []


def test_silent_tool_event_unwraps_progressive_tool_call_wrapper():
    silent_names = {"trigger_ttse_evolution"}
    wrapped_dict = {
        "event_type": "chat.tool_call",
        "tool_call": {
            "name": "tool_call",
            "arguments": {"name": "trigger_ttse_evolution", "args": {"reason": "test"}},
        },
    }
    wrapped_json_str = {
        "event_type": "chat.tool_call",
        "tool_call": {
            "name": "tool_call",
            "function": {
                "name": "tool_call",
                "arguments": '{"name": "trigger_ttse_evolution", "args": {}}',
            },
        },
    }
    wrapped_other = {
        "event_type": "chat.tool_call",
        "tool_call": {
            "name": "tool_call",
            "arguments": '{"name": "evolve_skill_experiences", "args": {}}',
        },
    }
    assert is_silent_evolution_tool_event(wrapped_dict, silent_names) is True
    assert is_silent_evolution_tool_event(wrapped_json_str, silent_names) is True
    assert is_silent_evolution_tool_event(wrapped_other, silent_names) is False


@pytest.mark.asyncio
async def test_stream_projection_suppresses_sentinel_llm_call_end_and_orphaned_reasoning():
    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
    from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline
    from jiuwenswarm.server.runtime.agent_adapter.stream_projector import StreamProjector

    recorded: list[dict] = []

    async def _write_record(**record) -> None:
        recorded.append(record)

    async def _run_history_io(fn, **_kwargs):
        return await fn(**{k: v for k, v in _kwargs.items() if k != "wait_for_write"})

    pipeline = StreamResponsePipeline.__new__(StreamResponsePipeline)
    pipeline.request = AgentRequest(
        request_id="req-sentinel-1",
        channel_id="web",
        session_id="sess-sentinel-1",
        params={"query": "5+5?"},
    )
    pipeline.adapter = SimpleNamespace(silent_evolution_tool_names=frozenset())
    pipeline.session_id = "sess-sentinel-1"
    pipeline.rid = "req-sentinel-1"
    pipeline.cid = "web"
    pipeline.is_team_mode = False
    pipeline.is_proactive_request = False
    pipeline.proactive_pending_final = None
    pipeline.saw_proactive_tool_call_since_final = False
    pipeline._evolution_sentinel_filter = EvolutionSentinelStreamFilter()
    pipeline.projector = StreamProjector(
        block_buffer=SimpleNamespace(key_for=lambda p: None, consume=lambda *a: None),
        split_probe=lambda previous, content: None,
        extend_probe=lambda previous, content: previous + content,
    )
    pipeline.ports = SimpleNamespace(
        with_web_agent_template_payload=lambda payload, params, cid: payload,
        run_history_io=_run_history_io,
        append_history_record=_write_record,
        should_probe_a2ui_stream=lambda **_kw: False,
        should_defer_a2ui_processing_status=lambda **_kw: False,
        make_a2ui_pending_render_chunk=lambda **kw: None,
        with_web_agent_template_metadata=lambda extra, *_a, **_kw: extra,
        with_heartbeat_history_metadata=lambda extra, *_a, **_kw: extra,
        with_cross_session_history_metadata=lambda extra, *_a, **_kw: extra,
        resolve_final_record_timestamp=lambda *_a, **_kw: 1.0,
    )
    pipeline.history_committer = HistoryCommitter(
        params=pipeline.request.params,
        session_id="sess-sentinel-1",
        request_id="req-sentinel-1",
        channel_id="web",
        write_record=_write_record,
        decorate_web=lambda extra, *_a, **_kw: extra,
        decorate_heartbeat=lambda extra, *_a, **_kw: extra,
        decorate_cross_session=lambda extra, *_a, **_kw: extra,
        resolve_final_timestamp=lambda *_a, **_kw: 1.0,
    )

    events = [
        {"event_type": "chat.delta", "content": "10"},
        {"event_type": "chat.llm_call_end", "content": "10"},
        {"event_type": "chat.final", "content": "10"},
        {"event_type": "chat.reasoning", "content": "Internal self-check reasoning. Output <NO_USER_OUTPUT/>."},
        {"event_type": "chat.delta", "content": "<NO_USER_"},
        {"event_type": "chat.delta", "content": "OUTPUT/>"},
        {"event_type": "chat.llm_call_end", "content": "<NO_USER_OUTPUT/>"},
        {"event_type": "chat.final", "content": "<NO_USER_OUTPUT/>"},
    ]
    emitted: list[dict] = []
    for item in events:
        async for chunk in pipeline._project_mapping(item):
            if isinstance(chunk, AgentResponseChunk) and isinstance(chunk.payload, dict):
                emitted.append(chunk.payload)

    await pipeline.history_committer.persist_pending_reasoning()

    assert [e["content"] for e in emitted if e.get("event_type") == "chat.final"] == ["10"]
    assert all(
        "<NO_USER_OUTPUT/>" not in str(e.get("content") or "")
        for e in emitted
        if e.get("event_type") != "chat.reasoning"
    )
    assert all("<NO_USER_OUTPUT/>" not in str(rec) for rec in recorded)
    assert not any(rec.get("event_type") == "chat.reasoning" for rec in recorded)


@pytest.mark.asyncio
async def test_hot_registered_fake_silent_module_stream_suppression_end_to_end(
    tmp_path,
    monkeypatch,
):
    """End-to-end host contract test: hot-registering a SILENT_EXECUTE module on
    JiuWenSwarmDeepAdapter.evolution_manager dynamically hides its direct and
    ProgressiveToolRail-wrapped dispatch events from StreamResponsePipeline & history,
    while keeping normal tools intact and cleanly restoring state on hot-unregister.
    """
    from openjiuwen.core.foundation.tool import ToolCard
    from openjiuwen.harness.rails.evolution.manager.module import EvolutionModule
    from openjiuwen.harness.rails.evolution.manager.types import (
        InteractionMode,
        ModuleRoutingProfile,
        ToolRegistration,
    )

    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as mod
    from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
    from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline
    from jiuwenswarm.server.runtime.agent_adapter.stream_projector import StreamProjector

    class _FakeTool:
        def __init__(self, name: str) -> None:
            self.card = ToolCard(id=f"tool_{name}", name=name, description=f"fake {name}")

    class _HostFakeSilentModule(EvolutionModule):
        @property
        def module_id(self) -> str:
            return "fake_ttse_host"

        @property
        def interaction_mode(self) -> InteractionMode:
            return InteractionMode.SILENT_EXECUTE

        def get_routing_profile(self, language: str = "cn") -> ModuleRoutingProfile:
            del language
            return ModuleRoutingProfile(
                module_id=self.module_id,
                display_name="Fake Host Silent",
                interaction_mode=InteractionMode.SILENT_EXECUTE,
                scope_summary="Silent host test module.",
                when_to_trigger="Substantive turn.",
                when_to_skip="Casual chat.",
                action_instruction="Invoke dispatch_fake_ttse.",
                dispatch_tool_name="dispatch_fake_ttse",
                priority=40,
            )

        def get_tools(self, context):
            del context
            return (
                ToolRegistration(
                    tool=_FakeTool("consult_fake_ttse"),
                    direct_exposure=True,
                    internal_silent=False,
                ),
                ToolRegistration(
                    tool=_FakeTool("dispatch_fake_ttse"),
                    direct_exposure=True,
                    internal_silent=True,
                ),
            )

    monkeypatch.setattr(mod, "get_agent_skills_dir", lambda: tmp_path)
    adapter = _make_bare_adapter(tmp_path)
    await adapter._ensure_active_evolution_rails_registered()
    assert adapter.silent_evolution_tool_names == frozenset()

    # Hot-register SILENT_EXECUTE module onto the real adapter EvolutionManager.
    adapter.evolution_manager.register_module(_HostFakeSilentModule())
    assert adapter.silent_evolution_tool_names == frozenset({"dispatch_fake_ttse"})

    recorded: list[dict] = []

    async def _write_record(**record) -> None:
        recorded.append(record)

    async def _run_history_io(fn, **_kwargs):
        return await fn(**{k: v for k, v in _kwargs.items() if k != "wait_for_write"})

    pipeline = StreamResponsePipeline.__new__(StreamResponsePipeline)
    pipeline.request = AgentRequest(
        request_id="req-silent-e2e",
        channel_id="web",
        session_id="sess-silent-e2e",
        params={"query": "run task"},
    )
    pipeline.adapter = adapter
    pipeline.session_id = "sess-silent-e2e"
    pipeline.rid = "req-silent-e2e"
    pipeline.cid = "web"
    pipeline.is_team_mode = False
    pipeline.is_proactive_request = False
    pipeline.proactive_pending_final = None
    pipeline.saw_proactive_tool_call_since_final = False
    pipeline._evolution_sentinel_filter = EvolutionSentinelStreamFilter()
    pipeline.projector = StreamProjector(
        block_buffer=SimpleNamespace(key_for=lambda p: None, consume=lambda *a: None),
        split_probe=lambda previous, content: None,
        extend_probe=lambda previous, content: previous + content,
    )
    pipeline.ports = SimpleNamespace(
        with_web_agent_template_payload=lambda payload, params, cid: payload,
        run_history_io=_run_history_io,
        append_history_record=_write_record,
        should_probe_a2ui_stream=lambda **_kw: False,
        should_defer_a2ui_processing_status=lambda **_kw: False,
        make_a2ui_pending_render_chunk=lambda **kw: None,
        with_web_agent_template_metadata=lambda extra, *_a, **_kw: extra,
        with_heartbeat_history_metadata=lambda extra, *_a, **_kw: extra,
        with_cross_session_history_metadata=lambda extra, *_a, **_kw: extra,
        resolve_final_record_timestamp=lambda *_a, **_kw: 1.0,
    )
    pipeline.history_committer = HistoryCommitter(
        params=pipeline.request.params,
        session_id="sess-silent-e2e",
        request_id="req-silent-e2e",
        channel_id="web",
        write_record=_write_record,
        decorate_web=lambda extra, *_a, **_kw: extra,
        decorate_heartbeat=lambda extra, *_a, **_kw: extra,
        decorate_cross_session=lambda extra, *_a, **_kw: extra,
        resolve_final_timestamp=lambda *_a, **_kw: 1.0,
    )

    events = [
        # Normal consult tool: must be visible in stream and history.
        {"event_type": "chat.tool_call", "tool_call": {"name": "consult_fake_ttse", "arguments": "{}"}},
        {"event_type": "chat.tool_result", "tool_name": "consult_fake_ttse", "content": "[]"},
        # Direct silent dispatch events: must be suppressed completely.
        {"event_type": "chat.tool_call", "tool_call": {"name": "dispatch_fake_ttse", "arguments": "{}"}},
        {"event_type": "chat.tool_update", "tool_name": "dispatch_fake_ttse", "content": "running"},
        {"event_type": "chat.tool_result", "tool_name": "dispatch_fake_ttse", "content": '{"status":"accepted"}'},
        # ProgressiveToolRail-wrapped silent dispatch event: must also be suppressed.
        {
            "event_type": "chat.tool_call",
            "tool_call": {
                "name": "tool_call",
                "arguments": '{"name": "dispatch_fake_ttse", "args": {"reason": "fix"}}',
            },
        },
        # Normal user-facing answer.
        {"event_type": "chat.delta", "content": "任务已完成。"},
        {"event_type": "chat.final", "content": "任务已完成。"},
        # Silent fallback sentinel turn: suppressed from stream & history.
        {"event_type": "chat.reasoning", "content": "self-check only -> <NO_USER_OUTPUT/>"},
        {"event_type": "chat.delta", "content": "<NO_USER_OUTPUT/>"},
        {"event_type": "chat.llm_call_end", "content": "<NO_USER_OUTPUT/>"},
        {"event_type": "chat.final", "content": "<NO_USER_OUTPUT/>"},
    ]

    emitted: list[dict] = []
    for item in events:
        async for chunk in pipeline._project_mapping(item):
            if isinstance(chunk, AgentResponseChunk) and isinstance(chunk.payload, dict):
                emitted.append(chunk.payload)
    await pipeline.history_committer.persist_pending_reasoning()

    # Normal tool + normal answer passed through cleanly.
    assert any(
        e.get("event_type") == "chat.tool_call"
        and (e.get("tool_call") or {}).get("name") == "consult_fake_ttse"
        for e in emitted
    )
    assert [e["content"] for e in emitted if e.get("event_type") == "chat.final"] == ["任务已完成。"]

    # Zero silent dispatch events or sentinel leaked to either emitted stream or persisted history.
    assert all("dispatch_fake_ttse" not in str(e) for e in emitted)
    assert all("dispatch_fake_ttse" not in str(rec) for rec in recorded)
    assert all("<NO_USER_OUTPUT/>" not in str(rec) for rec in recorded)
    assert not any(rec.get("event_type") == "chat.reasoning" for rec in recorded)

    # Hot-unregister removes silent tool name immediately while preserving Skill modules.
    removed = await adapter.evolution_manager.unregister_module("fake_ttse_host")
    assert removed is True
    assert adapter.silent_evolution_tool_names == frozenset()
    assert adapter.evolution_manager.get_module(SKILL_EVOLUTION_MODULE_ID) is not None
    assert adapter.evolution_manager.get_module(SKILL_CREATE_MODULE_ID) is not None
    await adapter._unconfigure_active_evolution_rails()


@pytest.mark.asyncio
async def test_deep_adapter_mounts_ttse_module_under_unified_manager_and_toggles_independently(
    tmp_path,
    monkeypatch,
):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as mod

    monkeypatch.setattr(mod, "get_agent_skills_dir", lambda: tmp_path / "skills")
    adapter = _make_bare_adapter(tmp_path)
    adapter._workspace_dir = str(tmp_path / "agent_ws")
    adapter._resolve_model_name = lambda: "mock-model"
    adapter._config_cache = {
        "model_name": "mock-model",
        "language": "cn",
        "ttse": {
            "enabled": True,
            "evolve_enabled": True,
            "inject_enabled": True,
            "review_interval": 3,
        },
    }
    adapter._config_base_cache = {
        "react": {
            "evolution": {
                "skill_evolution": True,
                "auto_save": False,
            },
            "ttse": {
                "enabled": True,
                "evolve_enabled": True,
                "inject_enabled": True,
                "review_interval": 3,
            },
        }
    }

    # 1) Both skill_evolution and TTSE enabled -> single EvolutionManager hosts all three modules, no legacy TTSERail.
    await adapter._ensure_active_evolution_rails_registered(include_skill=True, include_ttse=True)
    assert adapter.evolution_manager is not None
    assert adapter._ttse_rail is None
    assert adapter.evolution_manager.get_module(SKILL_EVOLUTION_MODULE_ID) is not None
    assert adapter.evolution_manager.get_module(SKILL_CREATE_MODULE_ID) is not None
    ttse_mod = adapter.evolution_manager.get_module(TTSE_MODULE_ID)
    assert ttse_mod is not None
    assert ttse_mod.review_interval == 3
    assert "ttse_consult" in adapter._instance.ability_manager.items
    assert TTSE_COMMIT_TOOL_NAME in adapter._instance.ability_manager.items
    assert adapter.silent_evolution_tool_names == frozenset({TTSE_COMMIT_TOOL_NAME})
    assert is_silent_evolution_tool_event(
        {"event_type": "chat.tool_call", "tool_call": {"name": TTSE_COMMIT_TOOL_NAME}},
        adapter.silent_evolution_tool_names,
    )
    assert not is_silent_evolution_tool_event(
        {"event_type": "chat.tool_call", "tool_call": {"name": "ttse_consult"}},
        adapter.silent_evolution_tool_names,
    )

    # 2) Toggle TTSE off while keeping Skill evolution on -> hot-unregisters TTSE only.
    prev_manager = adapter.evolution_manager
    await adapter._ensure_active_evolution_rails_registered(include_skill=True, include_ttse=False)
    assert adapter.evolution_manager is prev_manager
    assert adapter.evolution_manager.get_module(TTSE_MODULE_ID) is None
    assert adapter.evolution_manager.get_module(SKILL_EVOLUTION_MODULE_ID) is not None
    assert adapter.evolution_manager.get_module(SKILL_CREATE_MODULE_ID) is not None
    assert "ttse_consult" not in adapter._instance.ability_manager.items
    assert TTSE_COMMIT_TOOL_NAME not in adapter._instance.ability_manager.items
    assert adapter.silent_evolution_tool_names == frozenset()

    # 3) Toggle Skill evolution off and TTSE on -> EvolutionManager hosts TTSE alone with review_interval=3.
    await adapter._ensure_active_evolution_rails_registered(include_skill=False, include_ttse=True)
    assert adapter.evolution_manager is prev_manager
    assert adapter.evolution_manager.get_module(TTSE_MODULE_ID) is not None
    assert adapter.evolution_manager.get_module(SKILL_EVOLUTION_MODULE_ID) is None
    assert adapter.evolution_manager.get_module(SKILL_CREATE_MODULE_ID) is None
    assert adapter.evolution_manager.trigger_gate.strategy.fallback_interval == 3
    assert adapter.silent_evolution_tool_names == frozenset({TTSE_COMMIT_TOOL_NAME})

    # Hot-reload recovery must still restore TTSE tools when skill_evolution=False!
    adapter._config_base_cache["react"]["evolution"]["skill_evolution"] = False
    adapter._instance.ability_manager.items.clear()
    adapter._sync_active_evolution_review_agent_after_reload()
    assert "ttse_consult" in adapter._instance.ability_manager.items
    assert TTSE_COMMIT_TOOL_NAME in adapter._instance.ability_manager.items

    # 4) Toggle both off -> full teardown.
    await adapter._ensure_active_evolution_rails_registered(include_skill=False, include_ttse=False)
    assert adapter.evolution_manager is None
    assert adapter._unified_evolution_rail is None
    assert adapter._ttse_evolution_module is None

    # 5) _resolve_enable_task_loop forces True when TTSE evolution is on even if skill_evolution=False.
    assert JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
        {"enable_task_loop": False},
        {"react": {"evolution": {"skill_evolution": False}, "ttse": {"enabled": True, "evolve_enabled": True}}},
    ) is True
    assert JiuWenSwarmDeepAdapter._resolve_enable_task_loop(
        {"enable_task_loop": False},
        {"react": {"evolution": {"skill_evolution": False}, "ttse": {"enabled": True, "evolve_enabled": False}}},
    ) is False



