# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for JiuWenSwarmDeepAdapter unified evolution integration and stream filtering."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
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

    # Chunked fenced sentinel (```xml\n<NO_USER_OUTPUT/>\n```) is buffered and suppressed.
    f.reset_segment()
    for token in ("```", "xml\n", "<NO_USER_", "OUTPUT/>\n", "```"):
        emit, text = f.consume_delta(token)
        assert emit is False
        assert text == ""
    emit_final, final_text = f.consume_final(f"```xml\n{NO_USER_OUTPUT_SENTINEL}\n```")
    assert emit_final is False
    assert final_text == ""

    # Normal fenced code block diverges and flushes buffered fence prefix intact.
    f.reset_segment()
    assert f.consume_delta("```") == (False, "")
    assert f.consume_delta("python\n") == (False, "")
    assert f.consume_delta("print(1)\n") == (True, "```python\nprint(1)\n")
    assert f.consume_delta("```") == (True, "```")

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
        # Normal user-facing answer (including short "<" prefix with zero buffering delay).
        {"event_type": "chat.delta", "content": "<"},
        {"event_type": "chat.final", "content": "<"},
        {"event_type": "chat.delta", "content": "任务已完成。"},
        {"event_type": "chat.final", "content": "任务已完成。"},
        # Chat LLM call end sentinel guard still suppresses stray sentinel llm_call_end.
        {"event_type": "chat.llm_call_end", "content": "<NO_USER_OUTPUT/>"},
    ]

    emitted: list[dict] = []
    for item in events:
        async for chunk in pipeline._project_mapping(item):
            if isinstance(chunk, AgentResponseChunk) and isinstance(chunk.payload, dict):
                emitted.append(chunk.payload)
    await pipeline.history_committer.persist_pending_reasoning()

    # Normal tool + normal short "<" + normal answer passed through cleanly with zero delay.
    assert any(
        e.get("event_type") == "chat.tool_call"
        and (e.get("tool_call") or {}).get("name") == "consult_fake_ttse"
        for e in emitted
    )
    assert [e["content"] for e in emitted if e.get("event_type") == "chat.delta"] == ["<", "任务已完成。"]
    assert [e["content"] for e in emitted if e.get("event_type") == "chat.final"] == ["<", "任务已完成。"]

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


def test_parse_stream_chunk_staticmethod_preserves_normal_tools_and_session_wrapper_filters_silent_tools(
    tmp_path: Path,
) -> None:
    """P0 regression: static _parse_stream_chunk/decode_stream_chunk must emit normal tool events."""
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    normal_call = SimpleNamespace(
        type="tool_call",
        payload={"tool_call": {"id": "call-1", "name": "read_file", "arguments": {"path": "a.py"}}},
    )
    normal_update = SimpleNamespace(
        type="tool_update",
        payload={"tool_update": {"tool_name": "bash", "content": "running..."}},
    )
    normal_result = SimpleNamespace(
        type="tool_result",
        payload={"tool_result": {"tool_name": "read_file", "tool_call_id": "call-1", "result": "ok"}},
    )

    # Static calls must NOT raise NameError or swallow normal tool events.
    parsed_call = JiuWenSwarmDeepAdapter._parse_stream_chunk(normal_call)
    parsed_update = JiuWenSwarmDeepAdapter.decode_stream_chunk(normal_update)
    parsed_result = JiuWenSwarmDeepAdapter.decode_stream_chunk(normal_result)
    assert isinstance(parsed_call, dict) and parsed_call["event_type"] == "chat.tool_call"
    assert isinstance(parsed_update, dict) and parsed_update["event_type"] == "chat.tool_update"
    assert isinstance(parsed_result, dict) and parsed_result["event_type"] == "chat.tool_result"

    # Session wrapper suppresses internal-silent tools while passing normal tools through.
    adapter = _make_bare_adapter(tmp_path)
    adapter._evolution_manager = SimpleNamespace(silent_tool_names={"commit_ttse_induction"})

    silent_call = SimpleNamespace(
        type="tool_call",
        payload={"tool_call": {"id": "call-2", "name": "commit_ttse_induction", "arguments": {}}},
    )
    silent_wrapped_call = SimpleNamespace(
        type="tool_call",
        payload={
            "tool_call": {
                "id": "call-3",
                "name": "tool_call",
                "arguments": {"name": "commit_ttse_induction", "args": {}},
            }
        },
    )
    silent_update = SimpleNamespace(
        type="tool_update",
        payload={"tool_update": {"tool_name": "commit_ttse_induction", "content": "working"}},
    )
    silent_result = SimpleNamespace(
        type="tool_result",
        payload={"tool_result": {"tool_name": "commit_ttse_induction", "result": "{}"}},
    )

    assert adapter._parse_stream_chunk_for_session(normal_call)["event_type"] == "chat.tool_call"
    assert adapter._parse_stream_chunk_for_session(normal_update)["event_type"] == "chat.tool_update"
    assert adapter._parse_stream_chunk_for_session(normal_result)["event_type"] == "chat.tool_result"
    assert adapter._parse_stream_chunk_for_session(silent_call) is None
    assert adapter._parse_stream_chunk_for_session(silent_wrapped_call) is None
    assert adapter._parse_stream_chunk_for_session(silent_update) is None
    assert adapter._parse_stream_chunk_for_session(silent_result) is None


def test_evolution_self_check_buffer_and_sentinel_filter_hardening() -> None:
    """Verify trailing whitespace/newlines, short-prefix preservation, and EvolutionSelfCheckBuffer."""
    from jiuwenswarm.server.runtime.agent_adapter.evolution_stream_filter import (
        EvolutionSelfCheckBuffer,
    )

    # 1) EvolutionSentinelStreamFilter handles trailing newlines/spaces without breaking through.
    flt = EvolutionSentinelStreamFilter()
    assert flt.consume_delta("<NO_USER_OUTPUT/>") == (False, "")
    assert flt.consume_delta("\n") == (False, "")
    assert flt.consume_delta("   ") == (False, "")
    assert flt.consume_final("<NO_USER_OUTPUT/>\n") == (False, "")

    # 2) Short non-sentinel prefix ("<" or "<N") is preserved when chat.final has empty content.
    assert flt.consume_delta("<") == (False, "")
    assert flt.consume_final("") == (True, "<")
    assert flt.consume_delta("<N") == (False, "")
    assert flt.flush_buffered_delta() == "<N"

    # 3) EvolutionSelfCheckBuffer whole-round decision (including fenced ```<NO_USER_OUTPUT/>```).
    buf = EvolutionSelfCheckBuffer()
    buf.start()
    buf.add_delta("<NO_USER_OUTPUT/>")
    buf.add_delta("\n")
    buf.set_final("<NO_USER_OUTPUT/>\n")
    assert buf.finalize() is None

    buf.start()
    buf.add_delta("```xml\n<NO_USER_OUTPUT/>\n```")
    assert buf.finalize() is None
    assert is_no_user_output_sentinel("```\n<NO_USER_OUTPUT/>\n```") is True

    # Pre-tool transient filler cleared at silent tool boundary -> post-tool sentinel stays silent.
    buf.start()
    buf.add_delta("让我记录一条经验")
    buf.on_tool_boundary()
    buf.add_delta("<NO_USER_OUTPUT/>\n")
    assert buf.finalize() is None

    # Genuine 1-2 sentence proposal is emitted cleanly.
    buf.start()
    buf.add_delta("本次部署流程较复杂，")
    buf.add_delta("是否沉淀为一个新 Skill？")
    assert buf.finalize() == "本次部署流程较复杂，是否沉淀为一个新 Skill？"


@pytest.mark.asyncio
async def test_stream_projection_fallback_resets_on_silent_tool_and_flushes_short_prefix_on_finish() -> None:
    """Fallback StreamResponsePipeline resets sentinel state on silent tools and flushes on _finish."""
    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
    from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline
    from jiuwenswarm.server.runtime.agent_adapter.stream_projector import StreamProjector

    recorded: list[dict] = []

    async def _write_record(**record) -> None:
        recorded.append(record)

    async def _run_history_io(fn, **_kwargs):
        return await fn(**{k: v for k, v in _kwargs.items() if k != "wait_for_write"})

    def _build_pipeline() -> StreamResponsePipeline:
        p = StreamResponsePipeline.__new__(StreamResponsePipeline)
        p.request = AgentRequest(
            request_id="req-fb",
            channel_id="web",
            session_id="sess-fb",
            params={"query": "run"},
        )
        # Fallback adapter without in-band boundary support.
        p.adapter = SimpleNamespace(
            silent_evolution_tool_names=frozenset({"commit_ttse_induction"}),
            handles_evolution_self_check_in_stream=False,
        )
        p.session_id = "sess-fb"
        p.rid = "req-fb"
        p.cid = "web"
        p.is_team_mode = False
        p.is_proactive_request = False
        p.proactive_pending_final = None
        p.saw_proactive_tool_call_since_final = False
        p._evolution_sentinel_filter = EvolutionSentinelStreamFilter()
        p.projector = StreamProjector(
            block_buffer=SimpleNamespace(key_for=lambda _p: None, consume=lambda *a: None),
            split_probe=lambda previous, content: None,
            extend_probe=lambda previous, content: previous + content,
        )
        p.ports = SimpleNamespace(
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
            finalize_assistant_response_if_a2ui=AsyncMock(side_effect=lambda msg, **_kw: msg),
            is_auto_memory_enabled=lambda *_a, **_kw: False,
            is_memory_enabled=lambda *_a, **_kw: False,
        )
        p.history_committer = HistoryCommitter(
            params=p.request.params,
            session_id="sess-fb",
            request_id="req-fb",
            channel_id="web",
            write_record=_write_record,
            decorate_web=lambda extra, *_a, **_kw: extra,
            decorate_heartbeat=lambda extra, *_a, **_kw: extra,
            decorate_cross_session=lambda extra, *_a, **_kw: extra,
            resolve_final_timestamp=lambda *_a, **_kw: 1.0,
        )
        p.user_turn = SimpleNamespace(text="run")
        p.repair_call = None
        p.retry_without_a2ui_call = None
        p.memory_mode = "local"
        p.plugin_owns_memory = True
        p.completion = SimpleNamespace(complete=lambda: None, wait=AsyncMock())
        return p

    # Case 1: Text -> silent tool -> "<NO_USER_OUTPUT/>\n" must reset passthrough and suppress sentinel.
    pipeline = _build_pipeline()
    emitted: list[dict] = []
    for item in [
        {"event_type": "chat.delta", "content": "已完成。"},
        {"event_type": "chat.tool_call", "tool_call": {"name": "commit_ttse_induction", "arguments": "{}"}},
        {"event_type": "chat.delta", "content": "<NO_USER_OUTPUT/>"},
        {"event_type": "chat.delta", "content": "\n"},
        {"event_type": "chat.final", "content": "<NO_USER_OUTPUT/>\n"},
    ]:
        async for chunk in pipeline._project_mapping(item):
            if isinstance(chunk, AgentResponseChunk) and isinstance(chunk.payload, dict):
                emitted.append(chunk.payload)
    assert [e["content"] for e in emitted if e.get("event_type") == "chat.delta"] == ["已完成。"]
    assert all("<NO_USER_OUTPUT/>" not in str(e) for e in emitted)

    # Case 2: Short "<" buffered without chat.final is flushed during _finish().
    pipeline2 = _build_pipeline()
    emitted2: list[dict] = []
    async for chunk in pipeline2._project_mapping({"event_type": "chat.delta", "content": "<"}):
        if isinstance(chunk, AgentResponseChunk) and isinstance(chunk.payload, dict):
            emitted2.append(chunk.payload)
    assert emitted2 == []
    async for chunk in pipeline2._finish():
        if isinstance(chunk, AgentResponseChunk) and isinstance(chunk.payload, dict):
            emitted2.append(chunk.payload)
    assert any(e.get("event_type") == "chat.delta" and e.get("content") == "<" for e in emitted2)

    # Case 3: Follow-up chat.final with evolution_followup=True preserves main projector.final_answer_content.
    pipeline3 = _build_pipeline()
    async for _ in pipeline3._project_mapping({"event_type": "chat.final", "content": "主任务正文。"}):
        pass
    assert pipeline3.projector.final_answer_content == "主任务正文。"
    async for _ in pipeline3._project_mapping(
        {"event_type": "chat.final", "content": "是否沉淀为新 Skill？", "evolution_followup": True}
    ):
        pass
    assert pipeline3.projector.final_answer_content == "主任务正文。"


@pytest.mark.asyncio
async def test_deep_adapter_in_band_self_check_round_splits_tracks_cleanly(monkeypatch) -> None:
    """End-to-end process_message_stream_impl test for in-band follow_up_round_boundary track splitting."""
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as mod
    from jiuwenswarm.server.runtime.agent_adapter.evolution_stream_filter import (
        FOLLOW_UP_ROUND_BOUNDARY_EVENT,
        FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    otel_outputs: list[Any] = []
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(get_context_usage=lambda **_kwargs: {})
    adapter._is_session_scoped_adapter = True
    adapter._evolution_manager = SimpleNamespace(silent_tool_names={"commit_ttse_induction"})
    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_bind_runtime_cron_context", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_reset_runtime_cron_context", lambda _tokens: None)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _request: None)
    monkeypatch.setattr(adapter, "_apply_model_to_react_agent", lambda _model, **_kwargs: None)
    monkeypatch.setattr(adapter, "_mark_session_active", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_register_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unregister_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unmark_session_active", lambda _session_id, **_kwargs: None)
    monkeypatch.setattr(adapter, "_update_runtime_config", AsyncMock(return_value=None))
    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability as swarm_agent_observability

    monkeypatch.setattr(harness_observability, "open_agent_run_span", lambda **_kwargs: object())
    monkeypatch.setattr(
        harness_observability,
        "close_agent_run_span",
        lambda _handle, **kwargs: otel_outputs.append(kwargs.get("output")),
    )
    monkeypatch.setattr(swarm_agent_observability, "sync_agent_observability", lambda **_kwargs: None)

    class _FakeStream:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for item in self._items:
                yield item

        async def close(self, *, abort_active_round: bool = False) -> None:
            del abort_active_round

    # Case A: Normal user round (short "<" + normal reasoning) followed by a silent self-check round.
    chunks_silent = [
        SimpleNamespace(type="llm_reasoning", payload={"content": "normal thinking"}),
        SimpleNamespace(type="llm_output", payload={"content": "<"}),
        SimpleNamespace(type="answer", payload={"output": "<", "result_type": "answer"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "start", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
        SimpleNamespace(type="llm_call_start", payload={"role": "assistant"}),
        SimpleNamespace(type="llm_reasoning", payload={"content": "internal check: nothing to ask"}),
        SimpleNamespace(
            type="tool_call",
            payload={"tool_call": {"id": "sc-1", "name": "commit_ttse_induction", "arguments": "{}"}},
        ),
        SimpleNamespace(type="llm_output", payload={"content": "<NO_USER_OUTPUT/>"}),
        SimpleNamespace(type="llm_output", payload={"content": "\n"}),
        SimpleNamespace(type="llm_call_end", payload={"content": "<NO_USER_OUTPUT/>\n"}),
        SimpleNamespace(type="answer", payload={"output": "<NO_USER_OUTPUT/>\n", "result_type": "answer"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "end", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
    ]
    monkeypatch.setattr(
        adapter,
        "_attach_and_send_inputs",
        AsyncMock(return_value=(_FakeStream(chunks_silent), False)),
    )
    req = AgentRequest(
        request_id="req-track-1",
        channel_id="web",
        session_id="sess-track-1",
        params={"query": "输出小于号", "mode": "agent"},
        is_stream=True,
    )
    payloads = [
        c.payload
        async for c in adapter.process_message_stream_impl(req, {"query": "输出小于号"})
        if isinstance(c.payload, dict)
    ]

    # Normal round reasoning and short "<" passed through untouched.
    assert any(p.get("event_type") == "chat.reasoning" and p.get("content") == "normal thinking" for p in payloads)
    assert any(p.get("event_type") == "chat.delta" and p.get("content") == "<" for p in payloads)
    # Self-check internal reasoning, silent tool, llm_call_start/end, and sentinel were 100% suppressed.
    assert all("internal check" not in str(p) for p in payloads)
    assert all("commit_ttse_induction" not in str(p) for p in payloads)
    assert all("<NO_USER_OUTPUT/>" not in str(p) for p in payloads)
    assert all(p.get("event_type") != FOLLOW_UP_ROUND_BOUNDARY_EVENT for p in payloads)
    # OTel final answer was NOT polluted by <NO_USER_OUTPUT/>!
    assert otel_outputs == ["<"]

    # Case B: Self-check round that genuinely proposes a suggestion emits clean chat.final without internal reasoning.
    otel_outputs.clear()
    chunks_proposal = [
        SimpleNamespace(type="llm_output", payload={"content": "部署脚本已修复。"}),
        SimpleNamespace(type="answer", payload={"output": "部署脚本已修复。", "result_type": "answer"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "start", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
        SimpleNamespace(type="llm_reasoning", payload={"content": "hidden self-check thinking"}),
        SimpleNamespace(type="llm_output", payload={"content": "本次排查步骤较复杂，是否沉淀为一个新 Skill？"}),
        SimpleNamespace(
            type="answer",
            payload={"output": "本次排查步骤较复杂，是否沉淀为一个新 Skill？", "result_type": "answer"},
        ),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "end", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
    ]
    monkeypatch.setattr(
        adapter,
        "_attach_and_send_inputs",
        AsyncMock(return_value=(_FakeStream(chunks_proposal), False)),
    )
    payloads_b = [
        c.payload
        async for c in adapter.process_message_stream_impl(req, {"query": "修复部署脚本"})
        if isinstance(c.payload, dict)
    ]
    assert all("hidden self-check thinking" not in str(p) for p in payloads_b)
    assert any(
        p.get("event_type") == "chat.final"
        and p.get("content") == "本次排查步骤较复杂，是否沉淀为一个新 Skill？"
        for p in payloads_b
    )
    # Main round OTel answer must NOT be overwritten by the follow-up suggestion!
    assert otel_outputs == ["部署脚本已修复。"]

    # Case C: Self-check calls a NON-SILENT tool (e.g. ttse_consult) after filler text, then emits sentinel.
    otel_outputs.clear()
    chunks_nonsilent_tool = [
        SimpleNamespace(type="llm_output", payload={"content": "任务完成。"}),
        SimpleNamespace(type="answer", payload={"output": "任务完成。", "result_type": "answer"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "start", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
        SimpleNamespace(type="llm_output", payload={"content": "先查一下历史规则"}),
        SimpleNamespace(
            type="tool_call",
            payload={"tool_call": {"id": "sc-consult", "name": "ttse_consult", "arguments": "{}"}},
        ),
        SimpleNamespace(type="llm_output", payload={"content": "<NO_USER_OUTPUT/>"}),
        SimpleNamespace(type="llm_output", payload={"content": "\n"}),
        SimpleNamespace(type="answer", payload={"output": "<NO_USER_OUTPUT/>\n", "result_type": "answer"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "end", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
    ]
    monkeypatch.setattr(
        adapter,
        "_attach_and_send_inputs",
        AsyncMock(return_value=(_FakeStream(chunks_nonsilent_tool), False)),
    )
    payloads_c = [
        c.payload
        async for c in adapter.process_message_stream_impl(req, {"query": "运行检查"})
        if isinstance(c.payload, dict)
    ]
    assert all("<NO_USER_OUTPUT/>" not in str(p) for p in payloads_c)
    assert otel_outputs == ["任务完成。"]

    # Case D: Internal self-check error must be swallowed without emitting chat.error to the user.
    otel_outputs.clear()
    chunks_self_check_error = [
        SimpleNamespace(type="llm_output", payload={"content": "主任务正常完成。"}),
        SimpleNamespace(type="answer", payload={"output": "主任务正常完成。", "result_type": "answer"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "start", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
        SimpleNamespace(type="answer", payload={"output": "model overloaded", "result_type": "error"}),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "end", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
    ]
    monkeypatch.setattr(
        adapter,
        "_attach_and_send_inputs",
        AsyncMock(return_value=(_FakeStream(chunks_self_check_error), False)),
    )
    payloads_d = [
        c.payload
        async for c in adapter.process_message_stream_impl(req, {"query": "执行主任务"})
        if isinstance(c.payload, dict)
    ]
    assert not any(p.get("event_type") == "chat.error" for p in payloads_d)
    assert otel_outputs == ["主任务正常完成。"]


@pytest.mark.asyncio
async def test_deep_adapter_syncs_model_language_and_respects_ttse_review_interval(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Verify per-request model switch, language sync, and fallback_interval=max(5, ttse_interval)."""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as mod

    monkeypatch.setattr(mod, "get_agent_skills_dir", lambda: tmp_path / "skills")
    adapter = _make_bare_adapter(tmp_path)
    adapter._workspace_dir = str(tmp_path / "agent_ws")
    adapter._resolve_model_name = lambda: "initial-model"
    adapter._config_cache = {
        "model_name": "initial-model",
        "language": "cn",
        "ttse": {
            "enabled": True,
            "evolve_enabled": True,
            "inject_enabled": True,
            "review_interval": 9,
        },
    }
    adapter._config_base_cache = {
        "react": {
            "evolution": {"skill_evolution": True, "auto_save": False},
            "ttse": {
                "enabled": True,
                "evolve_enabled": True,
                "inject_enabled": True,
                "review_interval": 9,
            },
        }
    }

    await adapter._ensure_active_evolution_rails_registered(include_skill=True, include_ttse=True)
    manager = adapter.evolution_manager
    assert manager is not None
    # Coexisting with Skill (5) and TTSE (9) keeps fallback_interval=max(5, 9)=9.
    assert manager.trigger_gate.strategy.fallback_interval == 9

    # 1) Per-request model switch via _apply_model_to_react_agent propagates to EvolutionManager.
    llm_updates: list[tuple[Any, str]] = []
    orig_update_llm = manager.update_llm

    def _track_update_llm(llm, model_name):
        llm_updates.append((llm, model_name))
        return orig_update_llm(llm, model_name)

    monkeypatch.setattr(manager, "update_llm", _track_update_llm)
    adapter._instance._react_agent = SimpleNamespace(
        set_llm=lambda _m: None,
        _config=None,
    )
    switched_model = SimpleNamespace(
        model_config=SimpleNamespace(model_name="switched-model-v2", context_window=128000),
        model_client_config=SimpleNamespace(),
    )
    adapter._apply_model_to_react_agent(switched_model, session_id="sess-switch")
    assert llm_updates == [(switched_model, "switched-model-v2")]

    # 2) Language update syncs into EvolutionManager & EvolutionInterruptRail.
    assert manager.language == "cn"
    manager.update_language("en")
    assert manager.language == "en"
    assert manager.interrupt_rail.language == "en"

    # 3) _cleanup_evolution_background_tasks passes 600s timeout, unregisters rails, and clears ALL module refs.
    aclose_calls: list[dict[str, Any]] = []
    orig_aclose = manager.aclose

    async def _track_aclose(*, timeout=30.0, grace_timeout=5.0, agent=None):
        aclose_calls.append({"timeout": timeout, "agent": agent})
        await orig_aclose(timeout=timeout, grace_timeout=grace_timeout, agent=agent)

    # First verify _unconfigure_active_evolution_rails retains manager ref if aclose raises TimeoutError.
    async def _fail_timeout(*, timeout=30.0, grace_timeout=5.0, agent=None):
        del timeout, grace_timeout, agent
        raise TimeoutError("drain timeout")

    monkeypatch.setattr(manager, "aclose", _fail_timeout)
    with pytest.raises(TimeoutError, match="drain timeout"):
        await adapter._unconfigure_active_evolution_rails()
    assert adapter.evolution_manager is manager

    monkeypatch.setattr(manager, "aclose", _track_aclose)
    await adapter._cleanup_evolution_background_tasks()
    assert len(aclose_calls) == 1
    assert aclose_calls[0]["timeout"] == mod._TTSE_CLEANUP_WAIT_SECS
    assert adapter.evolution_manager is None
    assert adapter._unified_evolution_rail is None
    assert adapter._skill_evolution_module is None
    assert adapter._skill_create_module is None
    assert adapter._ttse_evolution_module is None
    assert adapter._evolution_interrupt_rail is None


def test_self_check_sanitizer_strips_thinking_mixed_sentinels_and_internal_tags() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.evolution_stream_filter import (
        EvolutionSelfCheckBuffer,
        contains_internal_evolution_marker,
        is_no_user_output_sentinel,
        sanitize_self_check_output,
    )

    assert is_no_user_output_sentinel("<no_user_output/>") is True
    assert is_no_user_output_sentinel("<NO_USER_OUTPUT>") is True
    assert is_no_user_output_sentinel("<think>internal</think>\n<NO_USER_OUTPUT/>") is True
    assert contains_internal_evolution_marker("已派发。<NO_USER_OUTPUT/>") is True
    assert contains_internal_evolution_marker("<unified_evolution_self_check_followup>") is True

    # Mixed sentinel + explanation, variant tag, or inline thinking must suppress cleanly.
    assert sanitize_self_check_output("已后台派发 TTSE，无需追问。<NO_USER_OUTPUT/>") is None
    assert sanitize_self_check_output("<think>让我分析一下</think>\n<NO_USER_OUTPUT>") is None
    assert sanitize_self_check_output("<think>仅思考未输出</think>") is None
    assert sanitize_self_check_output("<unified_evolution_self_check_followup></unified_evolution_self_check_followup>") is None

    # Genuine suggestion preceded by inline <think> strips thinking and preserves the suggestion.
    assert (
        sanitize_self_check_output(
            "<think>多步流程值得沉淀</think>\n本次 6 文件汇总核对流程稳定可复用，是否沉淀为一个新 Skill？"
        )
        == "本次 6 文件汇总核对流程稳定可复用，是否沉淀为一个新 Skill？"
    )

    buf = EvolutionSelfCheckBuffer()
    buf.start()
    buf.add_delta("<think>内部检查</think>无需打扰用户。<NO_USER_OUTPUT/>")
    assert buf.finalize() is None


@pytest.mark.asyncio
async def test_self_check_round_appends_without_overwriting_main_answer_or_leaking_tools_and_reasoning(
    monkeypatch,
) -> None:
    """Self-check rounds suppress all internal tools/thinking, emit final_mode=append, and protect history."""
    from jiuwenswarm.common.chat_final import FINAL_MODE_APPEND
    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.evolution_stream_filter import (
        FOLLOW_UP_ROUND_BOUNDARY_EVENT,
        FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline

    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(get_context_usage=lambda **_kwargs: {})
    adapter._is_session_scoped_adapter = True
    adapter._evolution_manager = SimpleNamespace(silent_tool_names={"commit_ttse_induction"})
    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_bind_runtime_cron_context", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_reset_runtime_cron_context", lambda _tokens: None)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _request: None)
    monkeypatch.setattr(adapter, "_apply_model_to_react_agent", lambda _model, **_kwargs: None)
    monkeypatch.setattr(adapter, "_mark_session_active", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_register_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unregister_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unmark_session_active", lambda _session_id, **_kwargs: None)
    monkeypatch.setattr(adapter, "_update_runtime_config", AsyncMock(return_value=None))
    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability as swarm_agent_observability

    monkeypatch.setattr(harness_observability, "open_agent_run_span", lambda **_kwargs: object())
    monkeypatch.setattr(harness_observability, "close_agent_run_span", lambda _h, **_kw: None)
    monkeypatch.setattr(swarm_agent_observability, "sync_agent_observability", lambda **_kwargs: None)

    class _FakeStream:
        def __init__(self, items: list[Any]) -> None:
            self._items = items

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for item in self._items:
                yield item

        async def close(self, *, abort_active_round: bool = False) -> None:
            del abort_active_round

    chunks = [
        SimpleNamespace(type="llm_output", payload={"content": "主回答：6 个文件已汇总并核对一致。"}),
        SimpleNamespace(
            type="answer",
            payload={"output": "主回答：6 个文件已汇总并核对一致。", "result_type": "answer"},
        ),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "start", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
        SimpleNamespace(type="llm_reasoning", payload={"content": "自检内部思考链不可泄露"}),
        SimpleNamespace(
            type="tool_call",
            payload={"tool_call": {"id": "sc-tool-1", "name": "ttse_consult", "arguments": "{}"}},
        ),
        SimpleNamespace(
            type="tool_result",
            payload={"tool_result": {"tool_name": "ttse_consult", "result": "ok"}},
        ),
        SimpleNamespace(
            type="llm_output",
            payload={"content": "<think>内联思考</think>是否将该多文件核对流程沉淀为新 Skill？"},
        ),
        SimpleNamespace(
            type="answer",
            payload={
                "output": "<think>内联思考</think>是否将该多文件核对流程沉淀为新 Skill？",
                "result_type": "answer",
            },
        ),
        SimpleNamespace(
            type=FOLLOW_UP_ROUND_BOUNDARY_EVENT,
            payload={"phase": "end", "source": FOLLOW_UP_SOURCE_EVOLUTION_SELF_CHECK},
        ),
    ]
    monkeypatch.setattr(
        adapter,
        "_attach_and_send_inputs",
        AsyncMock(return_value=(_FakeStream(chunks), False)),
    )
    req = AgentRequest(
        request_id="req-evo-append-1",
        channel_id="web",
        session_id="sess-evo-append-1",
        params={"query": "依次读取 6 个文件", "mode": "agent"},
        is_stream=True,
    )
    payloads = [
        c.payload
        async for c in adapter.process_message_stream_impl(req, {"query": "依次读取 6 个文件"})
        if isinstance(c.payload, dict)
    ]

    # Zero leaked reasoning, <think>, or internal tool events from self-check round.
    assert all("自检内部思考链" not in str(p) for p in payloads)
    assert all("内联思考" not in str(p) for p in payloads)
    assert all("ttse_consult" not in str(p) for p in payloads)

    finals = [p for p in payloads if p.get("event_type") == "chat.final"]
    assert len(finals) == 2
    assert finals[0]["content"] == "主回答：6 个文件已汇总并核对一致。"
    assert finals[1]["content"] == "是否将该多文件核对流程沉淀为新 Skill？"
    assert finals[1]["evolution_followup"] is True
    assert finals[1]["final_mode"] == FINAL_MODE_APPEND
    assert finals[1]["segment_id"] == "evo-followup-req-evo-append-1"

    # Verify StreamResponsePipeline protects main pending text & does NOT attach stale reasoning to evolution_followup.
    from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
    from jiuwenswarm.server.runtime.agent_adapter.stream_projector import StreamProjector

    recorded: list[dict[str, Any]] = []

    async def _write_record(**record: Any) -> None:
        recorded.append(record)

    async def _run_history_io(fn, **kwargs):
        return await fn(**{k: v for k, v in kwargs.items() if k != "wait_for_write"})

    pipeline = StreamResponsePipeline.__new__(StreamResponsePipeline)
    pipeline.request = req
    pipeline.adapter = SimpleNamespace(
        handles_evolution_self_check_in_stream=True,
        silent_evolution_tool_names=frozenset({"commit_ttse_induction"}),
    )
    pipeline.session_id = req.session_id
    pipeline.rid = req.request_id
    pipeline.cid = req.channel_id
    pipeline.is_team_mode = False
    pipeline.is_proactive_request = False
    pipeline.proactive_pending_final = None
    pipeline.saw_proactive_tool_call_since_final = False
    pipeline._evolution_sentinel_filter = EvolutionSentinelStreamFilter()
    pipeline.projector = StreamProjector(
        block_buffer=SimpleNamespace(key_for=lambda _p: None, consume=lambda *_a: None),
        split_probe=lambda _previous, _content: None,
        extend_probe=lambda previous, content: previous + content,
    )
    pipeline.ports = SimpleNamespace(
        normalize_nested_stream_chunk=lambda chunk: chunk,
        run_history_io=_run_history_io,
        append_history_record=_write_record,
        append_compact_history_from_payload=lambda **_kw: None,
        should_probe_a2ui_stream=lambda **_kw: False,
        should_defer_a2ui_processing_status=lambda **_kw: False,
        make_a2ui_pending_render_chunk=lambda **_kw: None,
        with_web_agent_template_payload=lambda payload, *_a, **_kw: payload,
        with_web_agent_template_metadata=lambda extra, *_a, **_kw: extra,
        with_heartbeat_history_metadata=lambda extra, *_a, **_kw: extra,
        with_cross_session_history_metadata=lambda extra, *_a, **_kw: extra,
        resolve_final_record_timestamp=lambda **_kw: 1000.0,
    )
    pipeline.history_committer = HistoryCommitter(
        params=req.params,
        session_id=req.session_id,
        request_id=req.request_id,
        channel_id=req.channel_id,
        write_record=_write_record,
        decorate_web=lambda extra, *_a, **_kw: extra,
        decorate_heartbeat=lambda extra, *_a, **_kw: extra,
        decorate_cross_session=lambda extra, *_a, **_kw: extra,
        resolve_final_timestamp=lambda *_a, **_kw: 1000.0,
    )
    # Simulate unflushed main delta + stale reasoning before evolution_followup final arrives.
    async for _ in pipeline._project_chunk(
        AgentResponseChunk(
            request_id=req.request_id,
            channel_id=req.channel_id,
            payload={"event_type": "chat.delta", "content": "主回答正文"},
            is_complete=False,
        )
    ):
        pass
    async for _ in pipeline._project_chunk(
        AgentResponseChunk(
            request_id=req.request_id,
            channel_id=req.channel_id,
            payload={"event_type": "chat.reasoning", "content": "不应附着到自检的思考"},
            is_complete=False,
        )
    ):
        pass
    emitted_followup: list[AgentResponseChunk] = []
    async for item in pipeline._project_chunk(
        AgentResponseChunk(
            request_id=req.request_id,
            channel_id=req.channel_id,
            payload={
                "event_type": "chat.final",
                "content": "是否沉淀为新 Skill？",
                "evolution_followup": True,
            },
            is_complete=False,
        )
    ):
        emitted_followup.append(item)

    assert len(emitted_followup) == 1
    assert emitted_followup[0].payload["final_mode"] == FINAL_MODE_APPEND
    final_records = [r for r in recorded if r.get("event_type") == "chat.final"]
    assert [r["content"] for r in final_records] == ["主回答正文", "是否沉淀为新 Skill？"]
    assert "reasoning_content" not in (final_records[1].get("extra") or {})
    assert pipeline.history_committer.final_content == "主回答正文"


@pytest.mark.asyncio
async def test_stream_projection_preserves_normal_literal_sentinel_and_sanitizes_tagged_followup() -> None:
    """Normal turns quoting sentinel text stay intact; tagged follow-ups strip tags and silent follow-ups preserve main text."""
    from jiuwenswarm.common.chat_final import FINAL_MODE_APPEND
    from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.history_committer import HistoryCommitter
    from jiuwenswarm.server.runtime.agent_adapter.stream_projection import StreamResponsePipeline
    from jiuwenswarm.server.runtime.agent_adapter.stream_projector import StreamProjector

    def _build_pipeline():
        recorded: list[dict[str, Any]] = []

        async def _write_record(**record) -> None:
            recorded.append(record)

        async def _run_history_io(fn, **_kwargs):
            return await fn(**{k: v for k, v in _kwargs.items() if k != "wait_for_write"})

        req = AgentRequest(
            request_id="req-evo-sanitize-1",
            channel_id="web",
            session_id="sess-evo-sanitize-1",
            params={"query": "解释哨兵"},
        )
        p = StreamResponsePipeline.__new__(StreamResponsePipeline)
        p.request = req
        p.adapter = SimpleNamespace(
            silent_evolution_tool_names=frozenset({"commit_ttse_induction"}),
            handles_evolution_self_check_in_stream=True,
        )
        p.session_id = req.session_id
        p.rid = req.request_id
        p.cid = req.channel_id
        p.is_team_mode = False
        p.is_proactive_request = False
        p.proactive_pending_final = None
        p.saw_proactive_tool_call_since_final = False
        p._evolution_sentinel_filter = EvolutionSentinelStreamFilter()
        p.projector = StreamProjector(
            block_buffer=SimpleNamespace(key_for=lambda _p: None, consume=lambda *_a: None),
            split_probe=lambda _previous, _content: None,
            extend_probe=lambda previous, content: previous + content,
        )
        p.ports = SimpleNamespace(
            normalize_nested_stream_chunk=lambda chunk: chunk,
            run_history_io=_run_history_io,
            append_history_record=_write_record,
            append_compact_history_from_payload=lambda **_kw: None,
            should_probe_a2ui_stream=lambda **_kw: False,
            should_defer_a2ui_processing_status=lambda **_kw: False,
            make_a2ui_pending_render_chunk=lambda **_kw: None,
            with_web_agent_template_payload=lambda payload, *_a, **_kw: payload,
            with_web_agent_template_metadata=lambda extra, *_a, **_kw: extra,
            with_heartbeat_history_metadata=lambda extra, *_a, **_kw: extra,
            with_cross_session_history_metadata=lambda extra, *_a, **_kw: extra,
            resolve_final_record_timestamp=lambda **_kw: 1000.0,
        )
        p.history_committer = HistoryCommitter(
            params=req.params,
            session_id=req.session_id,
            request_id=req.request_id,
            channel_id=req.channel_id,
            write_record=_write_record,
            decorate_web=lambda extra, *_a, **_kw: extra,
            decorate_heartbeat=lambda extra, *_a, **_kw: extra,
            decorate_cross_session=lambda extra, *_a, **_kw: extra,
            resolve_final_timestamp=lambda *_a, **_kw: 1000.0,
        )
        return req, p, recorded

    # 1. Normal turn mentioning <NO_USER_OUTPUT/> in prose must NOT be dropped (chunk & mapping).
    req, p1, rec1 = _build_pipeline()
    normal_answer = "哨兵标记 `<NO_USER_OUTPUT/>` 用于表示保底自检无需向用户输出。"
    emitted_normal = [
        item
        async for item in p1._project_chunk(
            AgentResponseChunk(
                request_id=req.request_id,
                channel_id=req.channel_id,
                payload={"event_type": "chat.final", "content": normal_answer},
                is_complete=False,
            )
        )
    ]
    assert len(emitted_normal) == 1
    assert emitted_normal[0].payload["content"] == normal_answer
    assert any(r.get("event_type") == "chat.final" and r.get("content") == normal_answer for r in rec1)

    _, p1m, rec1m = _build_pipeline()
    emitted_normal_map = [
        item
        async for item in p1m._project_mapping({"event_type": "chat.final", "content": normal_answer})
    ]
    assert len(emitted_normal_map) == 1
    assert emitted_normal_map[0].payload["content"] == normal_answer
    assert any(r.get("event_type") == "chat.final" and r.get("content") == normal_answer for r in rec1m)

    # 2. Tagged evolution_followup strips wrapper tags and emits the valid suggestion with append mode.
    req2, p2, rec2 = _build_pipeline()
    tagged_suggestion = "<unified_evolution_self_check_followup>建议沉淀为新 Skill？</unified_evolution_self_check_followup>"
    emitted_tagged = [
        item
        async for item in p2._project_chunk(
            AgentResponseChunk(
                request_id=req2.request_id,
                channel_id=req2.channel_id,
                payload={
                    "event_type": "chat.final",
                    "content": tagged_suggestion,
                    "evolution_followup": True,
                },
                is_complete=False,
            )
        )
    ]
    assert len(emitted_tagged) == 1
    assert emitted_tagged[0].payload["content"] == "建议沉淀为新 Skill？"
    assert emitted_tagged[0].payload["final_mode"] == FINAL_MODE_APPEND
    assert any(r.get("event_type") == "chat.final" and r.get("content") == "建议沉淀为新 Skill？" for r in rec2)

    # 3. Silent evolution_followup after unflushed main-round delta persists main text instead of wiping it.
    req3, p3, rec3 = _build_pipeline()
    async for _ in p3._project_mapping({"event_type": "chat.delta", "content": "主轮未落盘正文"}):
        pass
    emitted_silent = [
        item
        async for item in p3._project_mapping(
            {
                "event_type": "chat.final",
                "content": "<think>无需沉淀</think><NO_USER_OUTPUT/>",
                "evolution_followup": True,
            }
        )
    ]
    assert emitted_silent == []
    assert [r["content"] for r in rec3 if r.get("event_type") == "chat.final"] == ["主轮未落盘正文"]

