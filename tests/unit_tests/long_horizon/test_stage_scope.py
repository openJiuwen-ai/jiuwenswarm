# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Stage scope provider and StageScopeRail: re-rooting, keep-list, rejection, evidence."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.core.single_agent.rail.base import AgentCallbackEvent
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail

from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import plan_hard_rejected
from jiuwenswarm.long_horizon.host.scope import (
    POLICY_FULL,
    POLICY_NONE,
    POLICY_READ_ONLY,
    CallRecord,
    StageScope,
    stage_scope,
)
from jiuwenswarm.long_horizon.host.scope_rail import StageScopeRail, build_stage_scope_rail
from jiuwenswarm.long_horizon.transport import normalize_tool_events


def _scope(root: Path, policy: str = POLICY_READ_ONLY, *, structured: bool = False, trusted=()) -> StageScope:
    return StageScope(run_id="run-1", stage="clarify", root=root, policy=policy,
                      allow_structured_output=structured, trusted_dirs=tuple(trusted),
                      record=CallRecord("clarify-1", "clarify"))


def _tool_ctx(name: str, arguments: dict | str, *, call_id: str = "call-1", result=None):
    tool_call = SimpleNamespace(id=call_id, name=name, arguments=arguments)
    inputs = SimpleNamespace(tool_call=tool_call, tool_name=name,
                             tool_args=arguments if isinstance(arguments, dict) else None,
                             tool_result=result, tool_msg=None)
    return SimpleNamespace(inputs=inputs, extra={}, exception=None)


class _Abilities:
    def __init__(self, names):
        self.cards = {name: ToolCard(name=name, description=name) for name in names}

    def list(self):
        return list(self.cards.values())

    def remove_ability(self, name):
        self.cards.pop(name)

    def add_ability(self, card, tool):
        self.cards[card.name] = card


def test_provider_builds_nothing_outside_a_stage():
    context = SimpleNamespace(project_dir="/project", trusted_dirs=["/t"])
    assert build_stage_scope_rail(context) is None
    assert context.project_dir == "/project"


def test_provider_rebinds_the_derived_context_without_touching_the_parent_list(tmp_path):
    parent_trusted = ["/already"]
    context = SimpleNamespace(project_dir="/project", trusted_dirs=parent_trusted)
    scope = _scope(tmp_path / "s0", trusted=("/extra",))
    with stage_scope(scope):
        rail = build_stage_scope_rail(context)
    assert isinstance(rail, StageScopeRail)
    assert context.project_dir == str(tmp_path / "s0")
    assert context.trusted_dirs == ["/already", str(tmp_path / "s0"), "/extra"]
    assert parent_trusted == ["/already"]
    assert scope.record.builds == 1


def test_rail_rejects_before_permission_approval_and_records_the_rejection(tmp_path):
    rail = StageScopeRail(_scope(tmp_path), build_attempt=1)
    assert rail.callback_priority(AgentCallbackEvent.BEFORE_TOOL_CALL) > PermissionInterruptRail.priority
    ctx = _tool_ctx("bash", {"command": "ls"})
    import asyncio

    asyncio.run(rail.before_tool_call(ctx))
    assert ctx.extra["_skip_tool"] is True
    assert isinstance(ctx.inputs.tool_msg, ToolMessage)
    assert "not available" in ctx.inputs.tool_result["error"]
    assert plan_hard_rejected(ctx)
    asyncio.run(rail.after_tool_call(ctx))  # the skipped call is not recorded twice
    events = rail.scope.record.events()
    assert [event["event_type"] for event in events] == ["chat.tool_call", "chat.tool_result"]
    normalized = normalize_tool_events(events)
    assert normalized[1]["success"] is False


def test_rail_confines_file_paths_to_the_stage_root(tmp_path):
    root = tmp_path / "view"
    root.mkdir()
    rail = StageScopeRail(_scope(root), build_attempt=1)
    import asyncio

    outside = _tool_ctx("read_file", {"file_path": str(tmp_path / "secret.txt")})
    asyncio.run(rail.before_tool_call(outside))
    assert outside.extra.get("_skip_tool") is True
    inside = _tool_ctx("read_file", json.dumps({"file_path": "src/a.py"}), call_id="call-2")
    asyncio.run(rail.before_tool_call(inside))
    assert "_skip_tool" not in inside.extra
    escape = _tool_ctx("grep", {"pattern": "x", "path": "../.."}, call_id="call-3")
    asyncio.run(rail.before_tool_call(escape))
    assert escape.extra.get("_skip_tool") is True


def test_full_policy_keeps_every_tool(tmp_path):
    rail = StageScopeRail(_scope(tmp_path, POLICY_FULL), build_attempt=1)
    import asyncio

    ctx = _tool_ctx("bash", {"command": "pytest"})
    asyncio.run(rail.before_tool_call(ctx))
    assert "_skip_tool" not in ctx.extra


def test_after_tool_call_records_paired_events_with_identity_and_success(tmp_path):
    scope = _scope(tmp_path)
    scope.record.begin_turn()
    rail = StageScopeRail(scope, build_attempt=1)
    import asyncio

    ctx = _tool_ctx("read_file", {"file_path": "a.py"}, result={"success": True, "content": "x = 1"})
    asyncio.run(rail.after_tool_call(ctx))
    events = scope.record.events(turn=1)
    assert {event["session_id"] for event in events} == {"clarify-1"}
    assert all(event["request_id"] == "clarify-1:t1:a1" for event in events)
    normalized = normalize_tool_events(events)
    assert normalized[0]["arguments"] == {"file_path": "a.py"}
    assert normalized[1]["success"] is True


def test_structured_output_events_are_not_investigation_evidence(tmp_path):
    scope = _scope(tmp_path, POLICY_NONE, structured=True)
    rail = StageScopeRail(scope, build_attempt=1)
    import asyncio

    ctx = _tool_ctx("structured_output", {"value": 1}, result={"success": True})
    asyncio.run(rail.before_tool_call(ctx))
    assert "_skip_tool" not in ctx.extra
    asyncio.run(rail.after_tool_call(ctx))
    assert scope.record.events() == []
    assert len(scope.record.events(include_structured_output=True)) == 2


def test_init_and_model_calls_prune_to_the_keep_list(tmp_path):
    rail = StageScopeRail(_scope(tmp_path), build_attempt=1)
    abilities = _Abilities(["read_file", "grep", "bash", "write_file", "task_tool"])
    agent = SimpleNamespace(ability_manager=abilities, system_prompt_builder=None)
    rail.init(agent)
    assert set(abilities.cards) == {"read_file", "grep"}
    abilities.cards["bash"] = ToolCard(name="bash", description="bash")
    inputs = SimpleNamespace(tools=[
        {"type": "function", "function": {"name": "read_file"}},
        {"type": "function", "function": {"name": "bash"}},
    ])
    ctx = SimpleNamespace(inputs=inputs)
    import asyncio
    from unittest import mock

    async def two_model_calls():
        # One agent round runs in one task, so the cwd is bound once.
        await rail.before_model_call(ctx)
        await rail.before_model_call(ctx)

    with mock.patch("openjiuwen.core.sys_operation.cwd.init_cwd") as init_cwd:
        asyncio.run(two_model_calls())
    assert set(abilities.cards) == {"read_file", "grep"}
    assert [item["function"]["name"] for item in inputs.tools] == ["read_file"]
    assert init_cwd.call_count == 1
    assert init_cwd.call_args.args[0] == str(tmp_path)


def test_policy_none_without_schema_keeps_no_tool(tmp_path):
    scope = _scope(tmp_path, POLICY_NONE)
    assert scope.allowed_tools() == frozenset()
    with_schema = _scope(tmp_path, POLICY_NONE, structured=True)
    assert with_schema.allowed_tools() == frozenset({"structured_output"})


@pytest.mark.parametrize("policy", [POLICY_READ_ONLY, POLICY_NONE])
def test_scoped_policies_are_path_scoped(tmp_path, policy):
    assert _scope(tmp_path, policy).path_scoped
    assert not _scope(tmp_path, POLICY_FULL).path_scoped


@pytest.mark.asyncio
async def test_real_file_tools_produce_evidence_the_lh_checks_accept(tmp_path):
    """Real read_file / grep output -> StageScopeRail events -> LH investigation evidence."""
    from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperationCard
    from openjiuwen.core.sys_operation.sys_operation import SysOperation
    from openjiuwen.harness.tools import filesystem

    from jiuwenswarm.long_horizon.clarification.event_evidence import investigation_tool_calls
    from jiuwenswarm.long_horizon.host.workspace import RunWorkspace

    project = tmp_path / "project"
    (project / "pkg").mkdir(parents=True)
    (project / "pkg" / "core.py").write_text("def parse(text):\n    return text.split(',')\n", encoding="utf-8")
    workspace = RunWorkspace(project, tmp_path / "artifacts")
    s0 = await workspace.freeze_s0()
    view = workspace.s0_view()
    scope = _scope(view)
    scope.record.begin_turn()
    rail = StageScopeRail(scope, build_attempt=1)
    operation = SysOperation(SysOperationCard(id="lh-evidence-test", mode=OperationMode.LOCAL,
                                              work_config=LocalWorkConfig()))

    async def call(tool, call_id, arguments):
        output = await tool.invoke(arguments)
        ctx = _tool_ctx(tool.card.name, arguments, call_id=call_id, result=output)
        ctx.inputs.tool_msg = ToolMessage(content=tool.render_for_llm(output), tool_call_id=call_id)
        await rail.before_tool_call(ctx)
        assert "_skip_tool" not in ctx.extra
        await rail.after_tool_call(ctx)

    await call(filesystem.GrepTool(operation, language="en"), "g1", {"pattern": "split", "path": str(view)})
    await call(filesystem.ReadFileTool(operation, language="en"), "r1", {"file_path": str(view / "pkg" / "core.py")})
    calls = investigation_tool_calls(scope.record.events(turn=1), s0.snapshot)
    by_name = {row.name: row for row in calls}
    assert by_name["grep"].successful and by_name["grep"].query == "split"
    assert by_name["read_file"].successful
    assert by_name["read_file"].path.endswith("pkg/core.py")
