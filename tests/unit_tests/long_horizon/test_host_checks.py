# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Host checks require both the session policy and the Leader's native shell."""

from __future__ import annotations

import asyncio
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperationCard
from openjiuwen.core.sys_operation.sys_operation import SysOperation

from jiuwenswarm.long_horizon.host.checks import CheckSpec, checks_digest, run_checks, run_command
from tests.unit_tests.long_horizon.check_host import check_leader

pytestmark = [pytest.mark.usefixtures("check_permissions"),
              pytest.mark.skipif(os.name == "nt", reason="checks run through bash")]


@pytest.mark.asyncio
async def test_native_checks_bind_results_to_the_candidate(tmp_path):
    checks = [
        CheckSpec(name="ok", command="""python3 -c 'from pathlib import Path; assert Path("marker.txt").is_file()'"""),
        CheckSpec(name="bad", command="""python3 -c 'import sys; print("boom", file=sys.stderr); sys.exit(3)'"""),
        CheckSpec(name="off", command="exit 1", disposition="suspended"),
    ]
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    verification = await run_checks(checks, cwd=tmp_path, candidate="p1", candidate_tree="tree-1",
                                    deadline_unix=None, leader=check_leader())
    assert verification.status == "failed"
    assert [(row.name, row.status, row.exit_code) for row in verification.results] == [
        ("ok", "passed", 0), ("bad", "failed", 3)]
    assert "boom" in verification.results[1].stderr_tail
    assert verification.bound_to("tree-1", checks_digest(checks))
    assert not verification.bound_to("tree-2", checks_digest(checks))
    assert "bad: failed" in verification.summary()


@pytest.mark.asyncio
async def test_no_active_check_is_unavailable_and_timeouts_are_reported(tmp_path):
    empty = await run_checks([], cwd=tmp_path, candidate="p0", candidate_tree="t", deadline_unix=None)
    assert empty.status == "unavailable" and empty.results == []
    started = time.monotonic()
    exit_code, _out, _err, timed_out = await run_command(
        "python3 -c 'import time; time.sleep(5)'", tmp_path, timeout=0.3, leader=check_leader(),
    )
    assert timed_out and exit_code is None and time.monotonic() - started < 4
    late = await run_checks([CheckSpec(name="late", command="true")], cwd=tmp_path, candidate="p0",
                            candidate_tree="t", deadline_unix=time.time() + 1)
    assert late.status == "timeout" and late.results[0].status == "skipped"


@pytest.mark.asyncio
async def test_leader_shell_runs_checks_with_explicit_cwd_and_default_always_on_guard(tmp_path):
    data = SimpleNamespace(exit_code=0, stdout="from leader", stderr="", timed_out=False)
    execute = AsyncMock(return_value=SimpleNamespace(code=0, message="", data=data))
    operation = SimpleNamespace(shell=lambda: SimpleNamespace(execute_cmd=execute))
    policy = {"enabled": False, "always_on_components": ["host_guard"], "host_guard": {"enabled": True}}
    leader = check_leader(operation=operation, policy=policy)
    result = await run_command("pytest -q", tmp_path, timeout=30, environment={"TEST": "1"}, leader=leader)
    assert result == (0, "from leader", "", False)
    execute.assert_awaited_once_with("pytest -q", cwd=str(tmp_path), timeout=30, environment={"TEST": "1"},
                                     shell_type="bash")


async def _assert_no_execution(tmp_path, leader):
    verification = await run_checks([CheckSpec(name="c", command="touch host-marker")], cwd=tmp_path,
                                    candidate="p1", candidate_tree="t", deadline_unix=None, leader=leader)
    assert verification.status == "failed" and verification.results[0].status == "error"
    assert verification.results[0].exit_code is None
    assert not (tmp_path / "host-marker").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local", "sandbox"])
async def test_missing_or_broken_shell_never_falls_back_to_the_host(tmp_path, mode):
    await _assert_no_execution(tmp_path, None)
    await _assert_no_execution(tmp_path, SimpleNamespace())
    for factory in (None, lambda: None, lambda: object(), Mock(side_effect=RuntimeError("no shell"))):
        operation = SimpleNamespace(mode=mode, shell=factory)
        await _assert_no_execution(tmp_path, check_leader(operation=operation))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["local", "sandbox"])
async def test_ambiguous_execution_failure_is_never_retried(tmp_path, mode):
    execute = AsyncMock(side_effect=RuntimeError("container gone"))
    operation = SimpleNamespace(mode=mode, shell=lambda: SimpleNamespace(execute_cmd=execute))
    await _assert_no_execution(tmp_path, check_leader(operation=operation))
    execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", [
    {"enabled": False},
    {"enabled": True, "tools": {"bash": "deny"}},
    {"enabled": True, "tools": {"bash": "ask"}},
])
async def test_non_allow_policy_never_reaches_shell(tmp_path, policy):
    execute = AsyncMock()
    operation = SimpleNamespace(shell=lambda: SimpleNamespace(execute_cmd=execute))
    await _assert_no_execution(tmp_path, check_leader(operation=operation, policy=policy))
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_ambiguous_or_broken_session_policy_never_reaches_shell(tmp_path):
    execute = AsyncMock()
    operation = SimpleNamespace(shell=lambda: SimpleNamespace(execute_cmd=execute))
    leader = check_leader(operation=operation)
    rail = leader.find_rails_by_type((object,))[0]
    session_id = leader.build_context.session_id
    leader.build_context.session_id = "other"
    await _assert_no_execution(tmp_path, leader)
    leader.build_context.session_id = session_id
    for rails in ([], [rail, rail], [SimpleNamespace(permission_key="other")]):
        leader.find_rails_by_type = Mock(return_value=rails)
        await _assert_no_execution(tmp_path, leader)
    leader.find_rails_by_type = Mock(return_value=[rail])
    rail.get_permission_snapshot = Mock(side_effect=RuntimeError("unavailable"))
    await _assert_no_execution(tmp_path, leader)
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_shell_allowlist_denial_is_an_error(tmp_path):
    operation = SysOperation(SysOperationCard(id="lh-deny", mode=OperationMode.LOCAL,
                                              work_config=LocalWorkConfig(shell_allowlist=["pwd"])))
    await _assert_no_execution(tmp_path, check_leader(operation=operation))


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    None,
    SimpleNamespace(data=SimpleNamespace(exit_code=0)),
    SimpleNamespace(code=1, message="access denied", data=SimpleNamespace(exit_code=0)),
    SimpleNamespace(code=0, data=None),
    SimpleNamespace(code=0, data=SimpleNamespace(exit_code=False)),
])
async def test_malformed_or_error_result_cannot_pass(tmp_path, result):
    execute = AsyncMock(return_value=result)
    operation = SimpleNamespace(shell=lambda: SimpleNamespace(execute_cmd=execute))
    await _assert_no_execution(tmp_path, check_leader(operation=operation))
    execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancellation_is_propagated_without_retry(tmp_path):
    execute = AsyncMock(side_effect=asyncio.CancelledError())
    operation = SimpleNamespace(shell=lambda: SimpleNamespace(execute_cmd=execute))
    with pytest.raises(asyncio.CancelledError):
        await run_command("true", tmp_path, timeout=30, leader=check_leader(operation=operation))
    execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_or_failed_execution_environment_does_not_run(tmp_path):
    execute = AsyncMock()
    leader = check_leader(operation=SimpleNamespace(shell=lambda: SimpleNamespace(execute_cmd=execute)))
    for resolver in (None, AsyncMock(return_value=None), AsyncMock(side_effect=RuntimeError("not initialized"))):
        leader.build_context.resolve_execution_environment = resolver
        await _assert_no_execution(tmp_path, leader)
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_native_harness_uses_registered_session_rail_and_member_environment(tmp_path):
    from uuid import uuid4

    from openjiuwen.agent_teams.harness.native_harness import NativeHarness
    from openjiuwen.core.runner.runner import Runner
    from openjiuwen.core.single_agent.schema.agent_card import AgentCard
    from openjiuwen.core.sys_operation.execution_environment import ExecutionEnvironment, current_execution_environment
    from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec, SysOperationSpec

    from jiuwenswarm.agents.swarm.context import SwarmBuildContext
    from tests.unit_tests.long_horizon.test_coding_scope import _model

    session_id = f"lh-check-{uuid4().hex}"
    context = SwarmBuildContext(session_id=session_id, project_dir=str(tmp_path))
    context.resolve_execution_environment = AsyncMock(return_value=ExecutionEnvironment(overrides={"LH_TEST": "bound"}))
    operation = SysOperationSpec(id=session_id, work_config=LocalWorkConfig())
    spec = DeepAgentSpec(
        card=AgentCard(id=uuid4().hex, name="leader"), sys_operation=operation, language="en", model=_model(),
        enable_model_anomaly_detection_rail=False, enable_read_image_multimodal=False,
    )
    leader = NativeHarness(spec, build_context=context)
    original_environment = current_execution_environment()
    try:
        await _assert_no_execution(tmp_path, leader)
        test_host = check_leader(SimpleNamespace(session_id=session_id))
        rail = test_host.find_rails_by_type((object,))[0]
        await leader.register_rail(rail)
        command = """python3 -c 'import os; print(os.environ["LH_TEST"])'"""
        result = await run_command(command, tmp_path, timeout=30, leader=leader, environment={"LH_TEST": "caller"})
        assert result == (0, "bound\n", "", False)
        assert current_execution_environment() is original_environment
        await leader.unregister_rail(rail)
        await _assert_no_execution(tmp_path, leader)
    finally:
        await leader.dispose()
        Runner.resource_mgr.remove_sys_operation(session_id)
