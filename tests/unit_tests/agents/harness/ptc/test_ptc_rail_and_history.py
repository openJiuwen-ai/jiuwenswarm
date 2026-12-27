# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for PTCRail tool partitioning, 11-tool TS signatures, and I-04 dual-channel history (PTC-V-12, V-15)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tests._support.ptc_test_gate import ptc_tests_enabled

from jiuwenswarm.agents.harness.ptc.config import PTC_GATEWAY_SUPPORTED

if not ptc_tests_enabled() or not PTC_GATEWAY_SUPPORTED:
    pytest.skip(
        "PTC unit tests require JIUWENSWARM_PTC_ENABLED=true and gateway PTC support",
        allow_module_level=True,
    )

pytestmark = pytest.mark.ptc
from openjiuwen.core.foundation.tool import ToolCard, ToolExposure
from openjiuwen.harness.rails.progressive_tool_rail import _NESTED_TOOL_CALL_KEY

from jiuwenswarm.agents.harness.common.prompt.priority_registry import (
    SYSTEM_PROMPT_PRIORITY_REGISTRY,
    SystemPromptPriority,
)
from jiuwenswarm.agents.harness.common.session_ops_service import (
    _build_context_messages_from_history,
)
from jiuwenswarm.agents.harness.ptc.declarations import (
    PTC_HIGH_FREQ_DIRECT_TOOLS,
    PTCTypeDeclarationGenerator,
)
from jiuwenswarm.agents.harness.ptc.config import PTCConfig
from jiuwenswarm.agents.harness.ptc.rail import PTC_PROMPT_SECTION_NAME, PTCRail
from jiuwenswarm.agents.harness.ptc.prompts import render_ptc_prompt_section, render_run_code_description
from jiuwenswarm.agents.harness.ptc.tools import (
    RunCodeTool,
    WaitCodeTool,
    build_run_code_input_params,
)
from jiuwenswarm.agents.harness.ptc.transformer import (
    PTC_ACTIVITY_EVENT_TYPE,
    PTCActivityTransformer,
    apply_outer_output_budget,
    truncate_summary,
)
from jiuwenswarm.server.runtime.session.query_messages import _NON_MESSAGES
from jiuwenswarm.server.runtime.session.session_history import _has_persistable_assistant_payload
from jiuwenswarm.server.wire_truncate import _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES


@dataclass
class _FakePromptBuilder:
    sections: dict[str, Any] = field(default_factory=dict)

    def add_section(self, section: Any) -> None:
        self.sections[section.name] = section

    def remove_section(self, name: str) -> None:
        self.sections.pop(name, None)


class _FakeAbilityManager:
    def __init__(self, cards: list[ToolCard]) -> None:
        self._cards = list(cards)

    def list_tool_cards(self) -> list[ToolCard]:
        return list(self._cards)

    def add(self, tool: Any) -> None:
        card = getattr(tool, "card", tool)
        if not any(c.name == card.name for c in self._cards):
            self._cards.append(card)


def _sample_tool_cards(*, optimized_search: bool = False) -> list[ToolCard]:
    search_params = (
        {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": ["list", "get_schema"]},
                "category": {"type": "string"},
                "keyword": {"type": "string"},
                "tool": {"type": "string"},
            },
            "required": ["operation"],
        }
        if optimized_search
        else {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        }
    )
    return [
        # Class A: outer direct exceptions
        ToolCard(id="ask_user", name="ask_user", description="Ask user", input_params={}),
        ToolCard(id="send_file_to_user", name="send_file_to_user", description="Send file", input_params={}),
        ToolCard(id="task_tool", name="task_tool", description="Delegate task", input_params={}),
        ToolCard(id="subagent_spawn", name="subagent_spawn", description="Spawn subagent", input_params={}),
        ToolCard(id="subagent_wait", name="subagent_wait", description="Wait subagent", input_params={}),
        ToolCard(id="visual_question_answering", name="visual_question_answering", description="VQA", input_params={}),
        # Class B: high-frequency DIRECT tools
        ToolCard(
            id="bash",
            name="bash",
            description="Run shell command",
            input_params={"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        ),
        ToolCard(id="todo_write", name="todo_write", description="Replace todo list", input_params={}),
        ToolCard(id="fetch_webpage", name="fetch_webpage", description="Fetch URL", input_params={}),
        ToolCard(
            id="read_file",
            name="read_file",
            description="Read file by path",
            input_params={"type": "object", "properties": {"file_path": {"type": "string"}}, "required": ["file_path"]},
        ),
        ToolCard(id="write_file", name="write_file", description="Write file", input_params={}),
        ToolCard(id="edit_file", name="edit_file", description="Edit file", input_params={}),
        ToolCard(
            id="grep",
            name="grep",
            description="Regex search",
            input_params={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "-B": {"type": "integer"},
                    "-i": {"type": "boolean"},
                },
                "required": ["pattern"],
            },
        ),
        ToolCard(id="glob", name="glob", description="Glob paths", input_params={}),
        ToolCard(id="skill_tool", name="skill_tool", description="Read skill", input_params={}),
        ToolCard(
            id="symphony_compose_graph", name="symphony_compose_graph", description="Plan task",
            input_params={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        ),
        ToolCard(id="tool_search", name="tool_search", description="Search deferred tools", input_params=search_params),
        ToolCard(
            id="tool_call",
            name="tool_call",
            description="Execute deferred tool",
            input_params={
                "type": "object",
                "properties": {"name": {"type": "string"}, "args": {"type": "object"}},
                "required": ["name", "args"],
            },
        ),
        # Class C: deferred / long-tail tools (including originally DIRECT non-11 tool)
        ToolCard(
            id="memory_search",
            name="memory_search",
            description="Search memory",
            input_params={},
            exposure=ToolExposure.DIRECT,
        ),
        ToolCard(
            id="mcp__demo__get-item",
            name="mcp__demo__get-item",
            description="Get MCP item",
            input_params={},
            exposure=ToolExposure.DEFERRED,
        ),
    ]


def test_ptc_entry_tools_remain_direct_under_progressive_exposure_policy():
    """PTC entry tools must bypass tool_search even when progressive loading is enabled."""
    from openjiuwen.core.single_agent.ability_manager import AbilityManager

    manager = AbilityManager()
    manager.set_tool_exposure_policy(True)
    run_code = RunCodeTool(manager=object(), context_provider=lambda **_: None)
    wait_code = WaitCodeTool(manager=object(), session_id_provider=lambda: "session")

    manager.add(run_code.card)
    manager.add(wait_code.card)

    assert manager.get("run_code").exposure is ToolExposure.DIRECT
    assert manager.get("wait_code").exposure is ToolExposure.DIRECT
    assert manager.get("run_code").get_exposure_declared() is True
    assert manager.get("wait_code").get_exposure_declared() is True


def test_run_code_contract_requires_plain_body_and_explains_result_channels():
    """The model-facing contract must prevent nested async IIFEs and output confusion."""
    for language, required_phrases in (
        (
            "en",
            (
                "runtime automatically provides the async wrapper",
                "Do not wrap the code in",
                "return <value>",
                "console.log",
            ),
        ),
        (
            "zh",
            (
                "运行时会自动提供异步外壳",
                "不要再包裹",
                "return <value>",
                "console.log",
            ),
        ),
    ):
        description = render_run_code_description((), language=language)
        for phrase in required_phrases:
            assert phrase in description

        code_description = build_run_code_input_params(language=language)["properties"]["code"]["description"]
        assert "IIFE" in code_description or "异步自调用" in code_description


@pytest.mark.asyncio
async def test_ptc_v15_rail_prompt_partition_and_11_tool_ts_signatures():
    """PTC-V-15: prompt priority 74, conflicting sections removed, outer surface & 11-tool TS signatures."""
    assert int(SystemPromptPriority.PTC_PROGRAMMATIC_TOOLS) == 74
    assert SYSTEM_PROMPT_PRIORITY_REGISTRY.priority_for(PTC_PROMPT_SECTION_NAME, 0) == 74

    cards = _sample_tool_cards(optimized_search=False)
    ability_mgr = _FakeAbilityManager(cards)

    class _FakeAgent:
        def __init__(self) -> None:
            self.ability_manager = ability_mgr

    builder = _FakePromptBuilder()
    builder.sections["progressive_tool_rules"] = object()
    builder.sections["tool_retrieval"] = object()

    rail = PTCRail(profile="work", language="en")
    rail.system_prompt_builder = builder  # type: ignore[assignment]
    agent = _FakeAgent()
    rail.init(agent)

    class _FakeInputs:
        def __init__(self, tools: list[Any]) -> None:
            self.tools = tools

    class _FakeSession:
        session_id = "sess-v15"

    class _FakeCtx:
        def __init__(self, tools: list[Any]) -> None:
            self.agent = agent
            self.session = _FakeSession()
            self.inputs = _FakeInputs(tools)

    ctx = _FakeCtx(list(ability_mgr.list_tool_cards()))
    await rail.before_model_call(ctx)  # type: ignore[arg-type]

    # Conflicting progressive sections removed; ptc_programmatic_tools injected at priority 74
    assert "progressive_tool_rules" not in builder.sections
    assert "tool_retrieval" not in builder.sections
    assert PTC_PROMPT_SECTION_NAME in builder.sections
    assert builder.sections[PTC_PROMPT_SECTION_NAME].priority == 74

    # Outer tools contain ONLY Class A + run_code/wait_code (NO bash/read_file/tool_search/tool_call/memory_search)
    outer_names = {c.name for c in ctx.inputs.tools}
    assert {"run_code", "wait_code", "ask_user", "send_file_to_user", "task_tool", "subagent_spawn", "subagent_wait", "visual_question_answering"} <= outer_names
    for hidden in ("bash", "read_file", "write_file", "grep", "tool_search", "tool_call", "memory_search", "mcp__demo__get-item"):
        assert hidden not in outer_names

    # run_code description embeds exact 11 high-frequency TS signatures with quoted hyphenated grep keys
    run_code_card = next(c for c in ctx.inputs.tools if c.name == "run_code")
    for name in PTC_HIGH_FREQ_DIRECT_TOOLS:
        assert f"{name}(" in run_code_card.description
    assert '"-B"?: number;' in run_code_card.description
    assert '"-i"?: boolean;' in run_code_card.description
    assert "task_tool" not in run_code_card.description
    assert "visual_question_answering" not in run_code_card.description
    assert "filenames: string[]" in run_code_card.description
    assert "start_line?: number" in run_code_card.description

    # Class C originally-DIRECT tool normalized to DEFERRED on this PTC-only instance
    mem_card = next(c for c in cards if c.name == "memory_search")
    assert mem_card.exposure == ToolExposure.DEFERRED

    # Single-source-of-truth: optimized tool_search schema flows directly into TS declaration
    opt_partition = PTCTypeDeclarationGenerator.partition_tools(_sample_tool_cards(optimized_search=True))
    opt_ts = PTCTypeDeclarationGenerator.render_ts_declarations(opt_partition.high_freq_direct_cards)
    assert 'operation: "list" | "get_schema";' in opt_ts
    assert "tool_search(args: {" in opt_ts
    assert "}): Promise<string>;" in opt_ts
    ptc_ts = PTCTypeDeclarationGenerator.render_ts_declarations(
        PTCTypeDeclarationGenerator.partition_tools(_sample_tool_cards()).high_freq_direct_cards
    )
    assert "Promise<any>" not in ptc_ts
    for name in PTC_HIGH_FREQ_DIRECT_TOOLS:
        assert f"{name}(" in ptc_ts
    assert "todo_write(args?: Record<string, any>): Promise<{ revision: string | null; todos: Array<{ id: string; content: string; status: string }> }>;" in ptc_ts
    assert "fetch_webpage(args?: Record<string, any>): Promise<string>;" in ptc_ts
    assert "write_file(args?: Record<string, any>): Promise<{ file_path: string; bytes_written: number; type: string; created: boolean; original_file: string | null }>;" in ptc_ts
    assert "tool_call(args: {" in ptc_ts
    assert "}): Promise<unknown>;" in ptc_ts
    assert (
        "tool_search(args: {\n"
        "      query: string;\n"
        "      limit?: number; // default 5\n"
        "    }): Promise<{ query: string; results: Array<{ name: string; description: string; "
        "parameters: Record<string, unknown> }>; count: number }>;"
    ) in ptc_ts
    assert "use its return value according to the TypeScript signature below" in render_run_code_description(
        opt_partition.high_freq_direct_cards, language="en"
    )
    assert "returns { query, results, count }" not in render_run_code_description(
        opt_partition.high_freq_direct_cards, language="en"
    )
    en_prompt = render_ptc_prompt_section(cards, language="en")
    assert "A deferred name shown in the catalogue, `ALL_TOOLS`, or model memory is not permission" in en_prompt
    assert "call `tool_call` before discovery" in en_prompt
    zh_prompt = render_ptc_prompt_section(cards, language="zh")
    assert "延迟目录、`ALL_TOOLS` 或模型记忆中出现的工具名不等于已获准调用" in zh_prompt
    assert "禁止在发现前调用 `tool_call`" in zh_prompt


def test_ptc_v12_dual_channel_history_isolation_and_oversized_output_spill(
    tmp_path: Path, monkeypatch
):
    """PTC-V-12: chat.ptc_activity persisted for UI but excluded from LLM cold recovery; >24KB spilled to disk."""
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.transformer.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    # 1) History allowlists / exclusions
    ptc_record = {
        "role": "assistant",
        "event_type": PTC_ACTIVITY_EVENT_TYPE,
        "content": "",
        "ptc_activity": {
            "run_id": "ptc_abc123",
            "parent_tool_call_id": "tc_1",
            "kind": "subcall_end",
            "tool_name": "read_file",
            "result_summary": truncate_summary("x" * 5000),
        },
    }
    assert len(ptc_record["ptc_activity"]["result_summary"]) == 2000
    assert _has_persistable_assistant_payload(
        content_text="",
        event_type=PTC_ACTIVITY_EVENT_TYPE,
        extra={"ptc_activity": ptc_record["ptc_activity"]},
    ) is True
    assert _has_persistable_assistant_payload(
        content_text="",
        event_type=PTC_ACTIVITY_EVENT_TYPE,
        extra={},
    ) is False
    assert PTC_ACTIVITY_EVENT_TYPE in _NON_MESSAGES
    assert PTC_ACTIVITY_EVENT_TYPE in _HISTORY_RESTORABLE_ASSISTANT_EVENT_TYPES

    # 2) Cold recovery (_build_context_messages_from_history) skips chat.ptc_activity
    #    and preserves paired outer run_code tool_call / tool_result
    history = [
        {"role": "user", "event_type": "chat.user", "content": "scan repo"},
        {
            "role": "assistant",
            "event_type": "chat.tool_call",
            "content": "",
            "tool_call": {
                "name": "run_code",
                "tool_call_id": "tc_1",
                "arguments": {"code": "return 1;", "description": "scan"},
            },
        },
        ptc_record,
        {
            "role": "assistant",
            "event_type": "chat.tool_result",
            "tool_call_id": "tc_1",
            "tool_name": "run_code",
            "rendered_result": "[PTC Status: Completed | run_id=ptc_abc123]",
        },
        {"role": "assistant", "event_type": "chat.final", "content": "Done scanning."},
    ]
    messages, skipped = _build_context_messages_from_history(history)
    assert skipped >= 1
    rendered_all = " ".join(str(getattr(m, "content", "")) for m in messages)
    assert "ptc_activity" not in rendered_all
    assert any(getattr(m, "tool_calls", None) for m in messages)
    assert any(getattr(m, "tool_call_id", None) == "tc_1" for m in messages)

    # 3) >24KB outer output spills to <sessions_dir>/<sid>/ptc_outputs/<run_id>.log
    huge = "HEAD_MARKER\n" + ("0123456789abcdef" * 2500) + "\nTAIL_MARKER"
    rendered, truncated, spilled = apply_outer_output_budget(
        huge, session_id="sess-v12", run_id="ptc_spill1", max_output_bytes=24_576
    )
    assert truncated is True
    assert spilled is not None
    assert spilled == tmp_path / "sessions" / "sess-v12" / "ptc_outputs" / "ptc_spill1.log"
    assert spilled.read_text(encoding="utf-8") == huge
    assert "HEAD_MARKER" in rendered
    assert "TAIL_MARKER" in rendered
    assert str(spilled) in rendered
    assert "Do NOT read and print the whole log verbatim" in rendered

    # Activity transformer format_outer_result also respects budget
    tf = PTCActivityTransformer(max_output_bytes=24_576)
    text, was_trunc, path2 = tf.format_outer_result(
        status_label="Completed",
        run_id="ptc_spill2",
        session_id="sess-v12",
        duration_seconds=0.42,
        subcall_count=3,
        console_delta="line1",
        has_return_value=True,
        return_value="ok",
    )
    assert was_trunc is False
    assert path2 is None
    assert "[PTC Status: Completed | run_id=ptc_spill2 | duration=0.42s | subcalls=3]" in text


@pytest.mark.asyncio
async def test_ptc_rail_add_ability_uninit_client_tool_and_session_isolation():
    """Review regression: add_ability/remove_ability, ToolCard(execution='client'), AbilityManager.execute & per-call session isolation."""
    import json
    from openjiuwen.core.foundation.tool.execution import ToolExecution

    registered: dict[str, tuple[ToolCard, Any]] = {}
    removed: list[str] = []
    executed_calls: list[tuple[Any, Any, Any]] = []

    class _RealisticAbilityManager:
        def __init__(self, cards: list[ToolCard]) -> None:
            self._cards = {c.name: c for c in cards}

        def list_tool_cards(self) -> list[ToolCard]:
            return list(self._cards.values())

        def add_ability(self, card: ToolCard, resource: Any) -> None:
            registered[card.name] = (card, resource)
            self._cards[card.name] = card

        def remove_ability(self, name: str) -> None:
            removed.append(name)
            self._cards.pop(name, None)

        async def execute(self, ctx: Any, tool_call: Any, session: Any = None):
            executed_calls.append((ctx, tool_call, session))
            # Real AbilityManager requires JSON string arguments and returns list[(raw, ToolMessage)]
            parsed = json.loads(tool_call.arguments)
            if parsed.get("deny"):
                return [("[PERMISSION_DENIED] blocked", object())]
            return [({"echo": parsed, "sid": session.session_id}, object())]

    client_card = ToolCard(
        id="client_editor_open",
        name="client_editor_open",
        description="Client-side editor action",
        input_params={},
        execution=ToolExecution.CLIENT,
    )
    read_card = ToolCard(
        id="read_file",
        name="read_file",
        description="Read file",
        input_params={"type": "object", "properties": {"file_path": {"type": "string"}}},
    )
    ability_mgr = _RealisticAbilityManager([client_card, read_card])

    class _FakeAgent:
        def __init__(self) -> None:
            self.ability_manager = ability_mgr

    agent = _FakeAgent()
    rail = PTCRail(profile="work", language="en")
    rail.init(agent)

    # 1) Uses add_ability(card, tool) and opts into _tool_callback_context
    assert set(registered.keys()) == {"run_code", "wait_code"}
    assert registered["run_code"][1].accepts_tool_callback_context is True
    assert registered["wait_code"][1].accepts_tool_callback_context is True

    # 2) ToolCard(execution=ToolExecution.CLIENT) is classified into Class A outer direct tools
    partition = PTCTypeDeclarationGenerator.partition_tools(ability_mgr.list_tool_cards())
    assert "client_editor_open" in partition.outer_direct_names
    assert "client_editor_open" not in partition.all_script_tool_names

    # 3) Per-call session / callback_context prevents cross-session overwrite under shared agent
    class _Sess:
        def __init__(self, sid: str) -> None:
            self.session_id = sid

    class _FakeCbCtx:
        def __init__(self, sess: _Sess, tc_id: str) -> None:
            self.agent = agent
            self.session = sess
            self.inputs = type("_In", (), {"tool_call": type("_TC", (), {"id": tc_id})()})()

    sess_a = _Sess("sess-A")
    sess_b = _Sess("sess-B")
    rail._active_session = sess_b
    rail._active_session_id = "sess-B"

    cb_a = _FakeCbCtx(sess_a, "tc-parent-A")
    exec_ctx_a = rail._build_execution_context(session=sess_a, callback_context=cb_a)
    assert exec_ctx_a.session_id == "sess-A"
    assert exec_ctx_a.session is sess_a

    # 4) _execute_host_tool calls AbilityManager.execute(ctx, ToolCall(arguments=<json>), session=sess_a)
    res = await exec_ctx_a.executor("read_file", {"file_path": "README.md"})
    assert res == {"echo": {"file_path": "README.md"}, "sid": "sess-A"}
    assert len(executed_calls) == 1
    call_ctx, call_tc, call_sess = executed_calls[0]
    assert call_ctx is cb_a
    assert call_sess is sess_a
    assert isinstance(call_tc.arguments, str)
    assert json.loads(call_tc.arguments) == {"file_path": "README.md"}

    # 5) [PERMISSION_DENIED] returned by AbilityManager.execute raises PermissionError
    with pytest.raises(PermissionError, match="PERMISSION_DENIED"):
        await exec_ctx_a.executor("read_file", {"deny": True})

    # 6) Symmetric uninit removes run_code and wait_code via remove_ability
    rail.uninit(agent)
    assert set(removed) == {"run_code", "wait_code"}


@pytest.mark.asyncio
async def test_ptc_host_execution_marks_deferred_call_as_nested_progressive_call():
    """PTC sub-calls must carry the ProgressiveToolRail nested-call marker."""
    observed: list[bool | None] = []

    class _AbilityManager:
        def get(self, name: str) -> Any:
            return ToolCard(
                id=name,
                name=name,
                description=name,
                input_params={},
                exposure=ToolExposure.DEFERRED,
            )

        async def execute(self, ctx: Any, tool_call: Any, session: Any = None):
            observed.append(ctx.extra.get(_NESTED_TOOL_CALL_KEY))
            return [({"ok": True}, object())]

    class _Agent:
        ability_manager = _AbilityManager()

    class _Session:
        session_id = "nested-marker-session"

    class _Context:
        agent = _Agent()
        session = _Session()
        extra: dict[str, Any] = {}
        inputs = type("_Inputs", (), {"tool_call": type("_ToolCall", (), {"id": "outer-call"})()})()

    rail = PTCRail(profile="work", language="en")
    rail.init(_Context.agent)
    context = rail._build_execution_context(session=_Context.session, callback_context=_Context())

    assert await context.executor("paid_search", {"query": "ptc"}) == {"ok": True}
    assert observed == [True]
    assert _NESTED_TOOL_CALL_KEY not in _Context.extra


@pytest.mark.asyncio
async def test_ptc_host_execution_keeps_nested_marker_until_all_sibling_calls_finish():
    """Concurrent PTC sub-calls must not clear the shared marker early."""
    release_first = asyncio.Event()
    release_second = asyncio.Event()
    started: list[int] = []

    class _AbilityManager:
        async def execute(self, ctx: Any, tool_call: Any, session: Any = None):
            call_number = len(started) + 1
            started.append(call_number)
            assert ctx.extra[_NESTED_TOOL_CALL_KEY] is True
            await (release_first if call_number == 1 else release_second).wait()
            return [({"call": call_number}, object())]

    class _Agent:
        ability_manager = _AbilityManager()

    class _Session:
        session_id = "nested-marker-concurrency-session"

    class _Context:
        agent = _Agent()
        session = _Session()
        extra: dict[str, Any] = {}

    rail = PTCRail(profile="work", language="en")
    rail.init(_Context.agent)
    context = rail._build_execution_context(session=_Context.session, callback_context=_Context())

    first = asyncio.create_task(context.executor("paid_search", {"query": "first"}))
    await asyncio.sleep(0)
    second = asyncio.create_task(context.executor("paid_search", {"query": "second"}))
    await asyncio.sleep(0)

    assert started == [1, 2]
    release_first.set()
    assert await first == {"call": 1}
    assert _Context.extra[_NESTED_TOOL_CALL_KEY] is True

    release_second.set()
    assert await second == {"call": 2}
    assert _NESTED_TOOL_CALL_KEY not in _Context.extra


@pytest.mark.asyncio
async def test_ptc_rail_before_model_call_emits_valid_context_window_tool_infos():
    """Inserted run_code/wait_code and deferred Class A tools must be ToolInfo, never ToolCard."""
    from openjiuwen.core.context_engine.base import ContextWindow
    from openjiuwen.core.foundation.tool import ToolCard, ToolInfo

    ask_card = ToolCard(id="ask_user", name="ask_user", description="ask", input_params={"type": "object"})
    switch_card = ToolCard(
        id="switch_mode_jiu",
        name="switch_mode",
        description="switch mode",
        input_params={"type": "object"},
        exposure=ToolExposure.DEFERRED,
    )
    enter_plan_card = ToolCard(
        id="enter_plan_m_jiu",
        name="enter_plan_mode",
        description="enter plan",
        input_params={"type": "object"},
        exposure=ToolExposure.DEFERRED,
    )
    exit_plan_card = ToolCard(
        id="exit_plan_mo_jiu",
        name="exit_plan_mode",
        description="exit plan",
        input_params={"type": "object"},
        exposure=ToolExposure.DEFERRED,
    )
    read_card = ToolCard(id="read_file", name="read_file", description="read", input_params={"type": "object"})

    ability_mgr = _FakeAbilityManager([ask_card, switch_card, enter_plan_card, exit_plan_card, read_card])

    class _FakeAgent:
        def __init__(self) -> None:
            self.ability_manager = ability_mgr

    agent = _FakeAgent()
    rail = PTCRail(profile="work", language="en")
    rail.init(agent)

    # Simulate ReactAgent passing ToolInfo list where run_code/wait_code and deferred Class A tools are absent.
    inputs = type("_Inputs", (), {"tools": [ask_card.tool_info(), read_card.tool_info()]})()
    ctx = type(
        "_Ctx",
        (),
        {
            "agent": agent,
            "session": type("_Sess", (), {"session_id": "sess-cw"})(),
            "inputs": inputs,
        },
    )()

    await rail.before_model_call(ctx)  # type: ignore[arg-type]

    names = [item.name for item in inputs.tools]
    assert names == ["run_code", "wait_code", "ask_user", "switch_mode", "enter_plan_mode", "exit_plan_mode"]
    assert all(isinstance(item, ToolInfo) for item in inputs.tools)

    window = ContextWindow(system_messages=[], context_messages=[], tools=inputs.tools)
    assert [tool.name for tool in window.get_tools()] == names


def test_ptc_prompts_enforce_batching_concurrency_session_discovery_and_single_run():
    """C3/C4/C5/C6/C7: bilingual prompt & run_code contract prevent serial loops, raw dumps, duplicate searches, and parallel run_code."""
    cards = _sample_tool_cards(optimized_search=False)
    partition = PTCTypeDeclarationGenerator.partition_tools(cards)

    en_prompt = render_ptc_prompt_section(partition.deferred_cards, language="en")
    zh_prompt = render_ptc_prompt_section(partition.deferred_cards, language="zh")
    en_desc = render_run_code_description(partition.high_freq_direct_cards, language="en")
    zh_desc = render_run_code_description(partition.high_freq_direct_cards, language="zh")

    # C3: Promise.all remains a runtime primitive, while the prompt steers models to frozen helpers.
    for text in (en_prompt, zh_prompt, en_desc, zh_desc):
        assert "Promise.all" in text
    assert "helpers.mapConcurrent" in en_prompt
    assert "helpers.mapConcurrent" in zh_prompt
    assert "helpers.mapConcurrentStream" in en_prompt
    assert "helpers.mapConcurrentStream" in zh_prompt
    assert "all-or-nothing semantics" in en_prompt
    assert "保留部分成功结果" in zh_prompt
    assert "all-or-nothing batches" in en_desc
    assert "all-or-nothing 语义" in zh_desc
    assert "items.slice(i, i + 8)" not in en_prompt
    assert "items.slice(i, i + 8)" not in zh_prompt

    # C4: Coarse-grained phases & anti-raw-dump / spill extraction rules
    assert "single-step REPL" in en_prompt
    assert "单步 REPL" in zh_prompt
    assert "ptc_outputs/*.log" in en_prompt
    assert "ptc_outputs/*.log" in zh_prompt

    # C8: store/load, return, and console are separate channels; helpers reduce fragile script boilerplate.
    for text in (en_prompt, zh_prompt, en_desc, zh_desc):
        assert "helpers.mapConcurrent" in text
        assert "helpers.mapConcurrentStream" in text
        assert "helpers.preview" in text
    assert "await store(\"pages\"" in en_prompt
    assert "await store(\"pages\"" in zh_prompt
    assert "Do not store values that no later script will load" in en_prompt
    assert "不要存储后续脚本不会 `load` 的值" in zh_prompt
    assert "Never print raw tool/file/web data" in en_desc
    assert "严禁打印原始大包" in zh_desc

    # C5: Session-scoped discovery reuse (no mandatory same-script re-search)
    assert "In the **same script**, first call" not in en_prompt
    assert "必须在**同一脚本内**先调用" not in zh_prompt
    assert "without repeating `tool_search`" in en_prompt
    assert "无需每次重搜" in zh_prompt
    assert "session-scoped" in en_desc
    assert "会话级复用" in zh_desc

    # C6: Single run_code per assistant turn + ACTIVE_RUN_EXISTS warning
    for text in (en_prompt, zh_prompt, en_desc, zh_desc):
        assert "ACTIVE_RUN_EXISTS" in text
    assert "one run_code per turn" in build_run_code_input_params(language="en")["properties"]["code"]["description"]
    assert "每轮仅调用 1 次 run_code" in build_run_code_input_params(language="zh")["properties"]["code"]["description"]

    # C7: Sandbox module ban & no blind repo-root ls in system prompt
    assert "`import`/`export`" in en_prompt
    assert "`import`/`export`" in zh_prompt
    assert "ls -la" in en_prompt
    assert "ls -la" in zh_prompt


@pytest.mark.asyncio
async def test_active_run_exists_error_guides_single_script_promise_all():
    """C6: ACTIVE_RUN_EXISTS message explicitly tells the model to batch into one run_code with Promise.all."""
    from jiuwenswarm.agents.harness.ptc.config import PTCConfig
    from jiuwenswarm.agents.harness.ptc.manager import (
        ACTIVE_RUN_EXISTS,
        PTCExecutionContext,
        PTCScriptRunManager,
        ScriptRunStatus,
    )
    from jiuwenswarm.agents.harness.ptc.runtime.base import ScriptExecutionOutcome, SessionMetrics

    gate = asyncio.Event()

    class _FakeSession:
        async def start(self, request, bridge, *, console_sink=None, yield_cb=None, store=None):
            if yield_cb is not None:
                yield_cb(1)
            await gate.wait()
            return ScriptExecutionOutcome(ok=True, metrics=SessionMetrics())

        async def terminate(self, reason: str, *, grace_ms: int = 1000) -> None:
            gate.set()

        async def close(self) -> None:
            pass

        def metrics(self) -> SessionMetrics:
            return SessionMetrics()

    class _FakeRuntime:
        def create_session(self, **kwargs: Any) -> _FakeSession:
            return _FakeSession()

    async def _noop(name: str, args: dict[str, Any]) -> Any:
        return {}

    mgr = PTCScriptRunManager(runtime=_FakeRuntime())  # type: ignore[arg-type]
    ctx = PTCExecutionContext(
        session_id="sess-c6",
        tool_names=("read_file",),
        all_tools=({"name": "read_file", "category": "filesystem", "description": "read"},),
        executor=_noop,
        config=PTCConfig(enabled=True),
    )

    first = await mgr.start_run("sess-c6", code="await yield_control();", description="first", ctx=ctx)
    assert first.status == ScriptRunStatus.YIELDED

    second = await mgr.start_run("sess-c6", code="return 2;", description="second", ctx=ctx)
    assert second.ok is False
    assert second.error_code == ACTIVE_RUN_EXISTS
    assert "Emit only ONE run_code call per turn" in second.rendered_text
    assert "Promise.all" in second.rendered_text
    assert "wait_code(run_id)" in second.rendered_text

    await mgr.cleanup_session("sess-c6", reason="test_cleanup")


def test_transformer_separates_console_budget_and_deduplicates_return(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.transformer.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    transformer = PTCActivityTransformer(max_output_bytes=8_192, max_console_output_bytes=64)

    duplicate, duplicate_truncated, duplicate_spill = transformer.format_outer_result(
        status_label="Completed",
        run_id="ptc_duplicate",
        session_id="sess-output",
        duration_seconds=0.1,
        subcall_count=0,
        console_delta='{"items":[1,2,3]}',
        has_return_value=True,
        return_value={"items": [1, 2, 3]},
    )
    assert "Console Output" not in duplicate
    assert '"items": [1, 2, 3]' in duplicate
    assert duplicate_truncated is False
    assert duplicate_spill is None

    bounded, bounded_truncated, bounded_spill = transformer.format_outer_result(
        status_label="Completed",
        run_id="ptc_console_cap",
        session_id="sess-output",
        duration_seconds=0.1,
        subcall_count=0,
        console_delta="x" * 1024,
        has_return_value=True,
        return_value={"count": 1},
    )
    assert "Console Output (truncated)" in bounded
    assert "PTC_CONSOLE_TRUNCATED" in bounded
    assert '"count": 1' in bounded
    assert bounded_truncated is False
    assert bounded_spill is None
def test_store_prompt_and_run_code_description_follow_the_feature_flag():
    cards = _sample_tool_cards()
    enabled_prompt = render_ptc_prompt_section(cards, language="en", store_enabled=True)
    enabled_description = render_run_code_description(cards, language="en", store_enabled=True)
    disabled_prompt = render_ptc_prompt_section(cards, language="en", store_enabled=False)
    disabled_description = render_run_code_description(cards, language="en", store_enabled=False)
    disabled_input_description = build_run_code_input_params(
        language="en", store_enabled=False
    )["properties"]["code"]["description"]

    assert "await store(key, value, desc?)" in enabled_prompt
    assert "await load(key)" in enabled_description
    assert "store" not in disabled_prompt.lower()
    assert "load" not in disabled_description.lower()
    assert "store only values" not in disabled_input_description.lower()
    assert "script will load" not in disabled_input_description.lower()


@pytest.mark.asyncio
async def test_compaction_store_reminder_is_emitted_once_per_window(tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.ptc.store.program_store import ProgramStore
    from jiuwenswarm.agents.harness.ptc.store.session_store import PTCSessionStore

    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.ptc.store.session_store.get_agent_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    session_store = PTCSessionStore("sess-reminder")
    program_store = ProgramStore(session_store=session_store, run_id="run-reminder")
    await program_store.prepare()
    await program_store.stage("scan", '{"hits":2}', "grep results")
    await program_store.commit()

    ability_mgr = _FakeAbilityManager(_sample_tool_cards())

    class _Agent:
        ability_manager = ability_mgr

    class _Session:
        session_id = "sess-reminder"

        def __init__(self) -> None:
            self.state: dict[str, Any] = {}

        def get_session_id(self) -> str:
            return self.session_id

        def get_state(self, key: str) -> Any:
            return self.state.get(key)

        def update_state(self, values: dict[str, Any]) -> None:
            self.state.update(values)

    class _Context:
        summary_compaction_id = "compact-1"

        def __init__(self) -> None:
            self.messages: list[Any] = []

        def get_messages(self, *, with_history: bool = False) -> list[Any]:
            return list(self.messages)

        async def add_messages(self, message: Any) -> None:
            self.messages.append(message)

    session = _Session()
    context = _Context()
    rail = PTCRail(profile="work", language="en", config=PTCConfig(enabled=True))
    rail.init(_Agent())
    ctx = type(
        "_Ctx",
        (),
        {"agent": _Agent(), "session": session, "context": context, "inputs": type("_Inputs", (), {"tools": []})()},
    )()

    await rail.before_model_call(ctx)  # type: ignore[arg-type]
    await rail.before_model_call(ctx)  # type: ignore[arg-type]
    assert len(context.messages) == 1
    assert context.messages[0].metadata["ptc_store_compaction_reminder"] is True
    assert "scan" in context.messages[0].content

    context.summary_compaction_id = "compact-2"
    await rail.before_model_call(ctx)  # type: ignore[arg-type]
    assert len(context.messages) == 2
