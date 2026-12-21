# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Explicit test Leaders with isolated local shell and session permission policy."""

from __future__ import annotations

from shlex import quote
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from openjiuwen.core.sys_operation import LocalWorkConfig, OperationMode, SysOperationCard
from openjiuwen.core.sys_operation.execution_environment import ExecutionEnvironment
from openjiuwen.core.sys_operation.sys_operation import SysOperation
from openjiuwen.harness.security.host import ToolPermissionHost

from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
    JiuwenSwarmPermissionInterruptRail,
)
from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import session_permission_key

CHECK_PERMISSION_KEYS: set[str] = set()

PRINTS_OK = "python3 -c " + quote(
    'import contextlib, io, runpy\n'
    'output = io.StringIO()\n'
    'with contextlib.redirect_stdout(output):\n'
    '    runpy.run_path("feature.py", run_name="__main__")\n'
    'assert output.getvalue().rstrip("\\n") == "ok"'
)


def check_leader(build_context: Any = None, *, operation: Any = None, policy: dict | None = None) -> Any:
    """Bind a test-owned operation and a real permission rail to a fake Leader."""
    async def resolve_environment():
        return ExecutionEnvironment()

    if build_context is None:
        build_context = SimpleNamespace(session_id=f"lh-check-{uuid4().hex}")
    build_context.resolve_execution_environment = resolve_environment
    if operation is None:
        operation = SysOperation(SysOperationCard(id="lh-check", mode=OperationMode.LOCAL,
                                                  work_config=LocalWorkConfig()))
    if policy is None:
        policy = {"enabled": True, "defaults": {"*": "allow"}}
    key = session_permission_key(build_context.session_id)
    rail = JiuwenSwarmPermissionInterruptRail(
        config=policy, permission_key=key, host=ToolPermissionHost(get_permissions_snapshot=lambda: policy),
    )
    CHECK_PERMISSION_KEYS.add(key)
    return SimpleNamespace(
        build_context=build_context, sys_operation=operation,
        find_rails_by_type=lambda classes: [rail] if isinstance(rail, classes) else [],
        is_registered_rail=lambda target: target is rail,
    )


def planned_feature(stage: str) -> dict | None:
    """A complete one-source contract and plan for the feature.py workflow fixture."""
    if stage == "pact-goal-contract":
        return {
            "goal_contract": {
                "schema": "pact-runtime/goal-contract/v1", "goal": "Add feature.py that prints ok",
                "acceptance_criteria": [{"id": "original-task-complete", "text": "feature.py prints ok"}],
                "non_goals": [],
            },
            "obligations": [{"sources": [1], "kind": "project", "ac_id": "original-task-complete", "command": ""}],
        }
    if stage == "pact-initial-plan":
        return {
            "schema": "pact-runtime/initial-plan/v1", "constraints": [],
            "missions": [{"id": "implement", "objective": "Print ok", "dependencies": [],
                          "target_ac_ids": ["original-task-complete"], "verification_intent": "Run feature.py"}],
        }
    return None
