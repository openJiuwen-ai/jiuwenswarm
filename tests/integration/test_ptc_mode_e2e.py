# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Dedicated PTC mode E2E integration tests (work & code profiles).

Verifies the full wired path with real ``AbilityManager``, real ``PTCRail``,
real in-process ``jiuwenswarm_ptc_v8`` (rusty_v8), ``chat.ptc_activity`` event
emission, ``history.jsonl`` persistence, cold-recovery message isolation, and
cross-repo Gateway <-> JiuwenSwarm mode/payload contracts.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.foundation.tool import Tool, ToolCard, ToolExposure
from openjiuwen.core.single_agent.ability_manager import AbilityManager
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs

from agent_gateway.channel_manager.web.web_connect import _WEB_FULL_PAYLOAD_EVENT_TYPES
from agent_gateway.common.mode_matrix import (
    is_ptc_mode,
    resolve_new_canonical_mode,
)
from jiuwenswarm.agents.harness.common.session_ops_service import (
    _build_context_messages_from_history,
)
from jiuwenswarm.agents.harness.ptc.config import (
    PTC_MODE_DISABLED,
    PTC_REQUIRES_FULL_ACCESS,
    validate_ptc_request_gate,
)
from jiuwenswarm.agents.harness.ptc.manager import get_ptc_run_manager
from jiuwenswarm.agents.harness.ptc.rail import PTC_PROMPT_SECTION_NAME, PTCRail
from jiuwenswarm.agents.harness.ptc.transformer import PTC_ACTIVITY_EVENT_TYPE
from jiuwenswarm.runtime.request import resolve_request_mode
from jiuwenswarm.server.runtime.agent_manager import _make_agent_cache_key
from jiuwenswarm.server.runtime.session.query_messages import _NON_MESSAGES
from jiuwenswarm.server.runtime.session.session_history import (
    _has_persistable_assistant_payload,
)


class _SimpleTool(Tool):
    def __init__(self, card: ToolCard, fn: Any) -> None:
        super().__init__(card)
        self._fn = fn

    async def invoke(self, inputs: dict[str, Any], **kwargs: Any) -> Any:
        return self._fn(inputs)

    async def stream(self, inputs: dict[str, Any], **kwargs: Any):
        yield self._fn(inputs)


@dataclass
class _StubPromptBuilder:
    sections: dict[str, Any] = field(default_factory=dict)

    def add_section(self, section: Any) -> None:
        self.sections[section.name] = section

    def remove_section(self, name: str) -> None:
        self.sections.pop(name, None)


class _RecordingSession:
    def __init__(self, session_id: str) -> None:
        self._session_id = session_id
        self.stream_events: list[Any] = []

    def get_session_id(self) -> str:
        return self._session_id

    async def write_stream(self, chunk: Any) -> None:
        self.stream_events.append(chunk)


class _NoopCallbackManager:
    async def execute(self, *args: Any, **kwargs: Any) -> None:
        return None


class _WiredAgent:
    def __init__(self, ability_manager: AbilityManager, prompt_builder: _StubPromptBuilder) -> None:
        self.ability_manager = ability_manager
        self.system_prompt_builder = prompt_builder
        self.agent_callback_manager = _NoopCallbackManager()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wire_mode", "expected_profile"),
    [
        ("ptc.work.normal", "work"),
        ("ptc.code.normal", "code"),
    ],
)
async def test_ptc_e2e_work_and_code_modes_run_code_activity_history_and_cold_recovery(
    monkeypatch,
    tmp_path: Path,
    wire_mode: str,
    expected_profile: str,
):
    """Full wired PTC E2E: gate -> PTCRail -> AbilityManager.execute(run_code) -> rusty_v8 -> history -> cold recovery."""
    monkeypatch.setenv("JIUWENSWARM_PTC_ENABLED", "true")

    # 1) Entry gate verification: full_access passes, default permission is rejected
    ok_gate = validate_ptc_request_gate(wire_mode, {"permissions": {"enabled": False}})
    assert ok_gate is None
    denied_gate = validate_ptc_request_gate(wire_mode, {"permissions": {"enabled": True}})
    assert denied_gate is not None
    assert denied_gate[0] == PTC_REQUIRES_FULL_ACCESS

    # 2) Build a real AbilityManager with mixed Class A/B/C tools
    ability_mgr = AbilityManager()
    read_calls: list[str] = []

    def fake_read_file(args: dict[str, Any]) -> dict[str, Any]:
        p = str(args.get("file_path") or "")
        read_calls.append(p)
        return {"path": p, "content": f"alpha\nbeta-from-{p}\ngamma"}

    def fake_grep(args: dict[str, Any]) -> dict[str, Any]:
        return {"pattern": args.get("pattern"), "matches": ["a.py:2", "b.py:2"]}

    tools = [
        _SimpleTool(
            ToolCard(
                id="read_file",
                name="read_file",
                description="Read file contents",
                input_params={
                    "type": "object",
                    "properties": {"file_path": {"type": "string"}},
                    "required": ["file_path"],
                },
            ),
            fake_read_file,
        ),
        _SimpleTool(
            ToolCard(
                id="grep",
                name="grep",
                description="Search files",
                input_params={
                    "type": "object",
                    "properties": {"pattern": {"type": "string"}},
                    "required": ["pattern"],
                },
            ),
            fake_grep,
        ),
        _SimpleTool(
            ToolCard(id="ask_user", name="ask_user", description="Ask user", input_params={}),
            lambda args: "asked",
        ),
        _SimpleTool(
            ToolCard(id="task_tool", name="task_tool", description="Delegate task", input_params={}),
            lambda args: "delegated",
        ),
        _SimpleTool(
            ToolCard(
                id="tool_search",
                name="tool_search",
                description="Search deferred tools",
                input_params={"type": "object", "properties": {"query": {"type": "string"}}},
            ),
            lambda args: [],
        ),
        _SimpleTool(
            ToolCard(
                id="tool_call",
                name="tool_call",
                description="Call deferred tool",
                input_params={"type": "object", "properties": {"name": {"type": "string"}}},
            ),
            lambda args: {},
        ),
        _SimpleTool(
            ToolCard(
                id="memory_search",
                name="memory_search",
                description="Search memory",
                exposure=ToolExposure.DEFERRED,
                input_params={},
            ),
            lambda args: {"hits": []},
        ),
    ]
    for tool in tools:
        ability_mgr.add_ability(tool.card, tool)

    prompt_builder = _StubPromptBuilder()
    agent = _WiredAgent(ability_mgr, prompt_builder)
    session_id = f"e2e-{expected_profile}-{tmp_path.name}"
    session = _RecordingSession(session_id)

    rail = PTCRail(profile=expected_profile, language="en" if expected_profile == "code" else "zh")
    rail.init(agent)

    try:
        # 3) Run before_model_call: verify outer tool filter & prompt section injection
        ctx = AgentCallbackContext(
            agent=agent,
            session=session,
            inputs=ModelCallInputs(
                tools=[t.card for t in tools] + [rail._run_code_tool.card, rail._wait_code_tool.card]
            ),
        )
        await rail.before_model_call(ctx)
        outer_names = {c.name for c in ctx.inputs.tools}
        assert {"run_code", "wait_code", "ask_user", "task_tool"} <= outer_names
        assert "read_file" not in outer_names
        assert "grep" not in outer_names
        assert "tool_search" not in outer_names
        assert PTC_PROMPT_SECTION_NAME in prompt_builder.sections

        # 4) Execute real run_code through AbilityManager.execute -> InProcessV8Runtime (rusty_v8)
        js_code = """
        const [f1, f2, g] = await Promise.all([
          tools.read_file({ file_path: "a.py" }),
          tools.read_file({ file_path: "b.py" }),
          tools.grep({ pattern: "beta" }),
        ]);
        console.log("scanned=" + g.matches.length);
        return { files: [f1.path, f2.path], matchCount: g.matches.length };
        """
        tool_call = ToolCall(
            id="tc_e2e_run_code_1",
            type="function",
            name="run_code",
            arguments=json.dumps(
                {
                    "code": js_code,
                    "description": f"E2E {expected_profile} parallel scan",
                    "yield_time_ms": 15000,
                }
            ),
        )
        results = await ability_mgr.execute(ctx, tool_call, session=session)
        assert len(results) == 1
        raw_result, tool_msg = results[0]
        rendered = str(getattr(tool_msg, "content", "") or raw_result)
        assert "[PTC Status: Completed" in rendered
        assert "scanned=2" in rendered
        assert '"matchCount": 2' in rendered
        assert set(read_calls) == {"a.py", "b.py"}

        # 5) Verify emitted chat.ptc_activity stream events
        activity_payloads: list[dict[str, Any]] = []
        for chunk in session.stream_events:
            payload = getattr(chunk, "payload", chunk)
            if isinstance(payload, dict) and payload.get("event_type") == PTC_ACTIVITY_EVENT_TYPE:
                activity_payloads.append(payload)

        kinds = [p["ptc_activity"]["kind"] for p in activity_payloads]
        assert "run_status" in kinds
        assert "subcall_start" in kinds
        assert "subcall_end" in kinds
        assert "console_chunk" in kinds
        run_ids = {p["ptc_activity"]["run_id"] for p in activity_payloads}
        assert len(run_ids) == 1
        assert all(
            p["ptc_activity"]["parent_tool_call_id"] == "tc_e2e_run_code_1"
            for p in activity_payloads
        )

        # 6) Verify I-04 history persistence & cold-recovery message isolation
        history_records: list[dict[str, Any]] = [
            {"role": "user", "content": "scan files in parallel"},
            {
                "role": "assistant",
                "event_type": "chat.tool_call",
                "tool_call": {
                    "id": "tc_e2e_run_code_1",
                    "name": "run_code",
                    "arguments": tool_call.arguments,
                },
            },
            *[
                {"role": "assistant", **payload}
                for payload in activity_payloads
            ],
            {
                "role": "assistant",
                "event_type": "chat.tool_result",
                "tool_name": "run_code",
                "tool_call_id": "tc_e2e_run_code_1",
                "result": rendered,
            },
            {
                "role": "assistant",
                "event_type": "chat.final",
                "content": "Found 2 matches across a.py and b.py.",
            },
        ]
        # Every chat.ptc_activity record must be persistable in history.jsonl
        for payload in activity_payloads:
            assert (
                _has_persistable_assistant_payload(
                    content_text="",
                    event_type=payload["event_type"],
                    extra={"ptc_activity": payload["ptc_activity"]},
                )
                is True
            )
        # Cold recovery / query_messages must filter out chat.ptc_activity
        assert PTC_ACTIVITY_EVENT_TYPE in _NON_MESSAGES
        recovered = _build_context_messages_from_history(history_records)
        recovered_blob = json.dumps(recovered, ensure_ascii=False, default=str)
        assert PTC_ACTIVITY_EVENT_TYPE not in recovered_blob
        assert "Found 2 matches across a.py and b.py." in recovered_blob

        # 7) after_invoke guarantees zero lingering active runs
        await rail.after_invoke(ctx)
        assert get_ptc_run_manager().get_active_handler(session_id) is None
    finally:
        rail.uninit(agent)


def test_ptc_e2e_gateway_mode_routing_and_gates(monkeypatch):
    """Cross-repo contract: Gateway mode matrix + web passthrough + JiuwenSwarm routing & cache isolation."""
    # Gateway mode matrix canonical resolution
    assert resolve_new_canonical_mode("ptc") == ("ptc", "work", "ptc.work.normal")
    assert resolve_new_canonical_mode("ptc.work") == ("ptc", "work", "ptc.work.normal")
    assert resolve_new_canonical_mode("ptc.code") == ("ptc", "code", "ptc.code.normal")
    assert resolve_new_canonical_mode("ptc.work.normal") == ("ptc", "work", "ptc.work.normal")
    assert resolve_new_canonical_mode("ptc.code.normal") == ("ptc", "code", "ptc.code.normal")
    assert is_ptc_mode("ptc.work.normal") is True
    assert is_ptc_mode("ptc.code.normal") is True
    assert PTC_ACTIVITY_EVENT_TYPE in _WEB_FULL_PAYLOAD_EVENT_TYPES

    # JiuwenSwarm owner mode & AgentManager cache key isolation
    from jiuwenswarm.runtime.request import resolve_agent_request_mode

    work_resolved = resolve_request_mode({"mode": "ptc.work.normal"}, resolve_agent_request_mode)
    code_resolved = resolve_request_mode({"mode": "ptc.code.normal"}, resolve_agent_request_mode)
    assert (work_resolved.manager_mode, work_resolved.sub_mode) == ("ptc", "work")
    assert (code_resolved.manager_mode, code_resolved.sub_mode) == ("ptc", "code")
    work_key = _make_agent_cache_key("ptc", "work", "/repo")
    code_key = _make_agent_cache_key("ptc", "code", "/repo")
    agent_work_key = _make_agent_cache_key("agent", "work", "/repo")
    agent_code_key = _make_agent_cache_key("agent", "code", "/repo")
    assert work_key.startswith("ptc:work:")
    assert code_key.startswith("ptc:code:")
    assert len({work_key, code_key, agent_work_key, agent_code_key}) == 4

    # Feature flag gate fail-closed when disabled
    monkeypatch.setenv("JIUWENSWARM_PTC_ENABLED", "false")
    disabled = validate_ptc_request_gate("ptc.work.normal", {"permissions": {"enabled": False}})
    assert disabled is not None
    assert disabled[0] == PTC_MODE_DISABLED
